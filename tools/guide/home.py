"""项目主页：暗夜极速层 → 明昼工作台与数值诚实 → 暗夜离线安全与双卡获取。"""

from base64 import b64encode

from .common import ASSETS, DOWNLOAD_URL, POLICY, icon, page_href
from .stages import stage


def hero_backdrop_css():
    raw = (ASSETS / 'hero-silk-field.webp').read_bytes()
    data = b64encode(raw).decode('ascii')
    return f'.hero-bg {{ background-image: url("data:image/webp;base64,{data}") }}'


def hero(edition):
    return f'''<section id="hero" class="hero" aria-label="GridStruct 项目主页">
<div class="hero-bg" aria-hidden="true"></div>
<div class="hero-flutes" aria-hidden="true"></div>
<div class="hero-veil" aria-hidden="true"></div>
<div class="hero-body">
<h1 class="hero-brand"><span class="hero-mark" aria-hidden="true">{edition.mark}</span><span>GridStruct</span></h1>
<p class="hero-tagline">本地离线的截图、识字与表格提取工具。</p>
<p class="hero-lead">随手框选、贴图核数，将复杂 PDF 与扫描表逐格校平直进 Excel，全程本机运行。</p>
{edition.hero_download()}
<div class="hero-footnote"><span>全本机离线 · <a href="{POLICY}">{icon("lock")}代码签名与隐私政策</a></span></div>
</div>
</section>'''


def capture_act(guide):
    content = stage(
        'capture',
        '随手唤起，即刻就绪',
        '在便携目录双击 GridStruct-V2.exe，或从开始菜单打开 GridStruct V2。程序常驻系统托盘，单击托盘图标或按下快捷键就能开始。',
        f'{guide}#capture',
        '查看截图全部操作与快捷键',
    )
    return f'''<section id="capture" class="act-theater">
<div class="container reveal">{content}</div>
</section>'''


def showroom_act(guide):
    cards = (
        ('dark', 'pin', '', '贴在桌面，拖选即求和',
         '截图按 <kbd>P</kbd> 或 <kbd>Alt+2</kbd> 钉在手边，按住 Shift 拖选金额实时汇总，混选百分数只计数绝不误加。'),
        ('light', 'words', '', '快捷识字，就地查词与划词翻译',
         '框选按 <kbd>O</kbd> 离线提取文字、悬停浮现财税术语释义，其他软件里按 <kbd>Alt+T</kbd> 即刻离线互译。'),
        ('light', 'grid', ' id="adjust"', '对着原图，亲手校准每一根网格线',
         '按 <kbd>R</kbd> 圈出目标表格，H / V 补线、D 删线，配合方向键 1 像素微调对齐并即刻重分格。'),
        ('dark', 'freeze', '', '冻结表头，多页报表从容收口',
         '拖动分界柄锁住首行首列，导出 Excel 后依然保持冻结；单页偶发失败只需重试那一页。'),
    )
    checker = ''.join(
        f'''<article class="checker-card checker-card--{tone}"{anchor}>
{stage(name)}
<div class="checker-meta"><h3>{title}</h3><p>{desc}</p></div>
</article>'''
        for tone, name, anchor, title, desc in cards
    )
    excel_stage = stage(
        'excel',
        '送进 Excel，守住每一处数值诚实',
        '在表格档按 <kbd>Ctrl+S</kbd> 导出工作簿，或按 <kbd>Ctrl+Shift+C</kbd> 复制整表直接粘贴。下面三件事，决定了导出来的表能不能直接进底稿。',
        f'{guide}#excel',
        '查看导出精度与公式防护',
    )
    return f'''<div id="showroom" class="act-showroom">
<div class="container">
<section id="desktop" class="reveal">
<div class="section-head">
<h2>核数、查词、调网格，样样顺手。</h2>
<p>日常核对随手贴图拖选求和与划词查词；面对复杂表格，1 像素校准网格线并冻结表头从容收口。</p>
<a class="inline-more" href="{guide}#desktop">{icon("description")}查看贴图与划词完整说明 →</a>
</div>
<div class="checker-grid">{checker}</div>
</section>
<section id="workbench" class="day-block reveal">
<div class="section-head section-head--center">
<h2>进入工作台，逐格对照原件核平。</h2>
<p>按 <kbd>T</kbd> 打开多页对账单或扫描表，用 <kbd>Ctrl+Tab</kbd> 切换文档与表格，让原图、结果与译文并排联动。</p>
<a class="inline-more" href="{guide}#workbench">{icon("description")}查看工作台完整指南 →</a>
</div>
{stage('workbench')}
</section>
<section id="excel" class="day-block reveal">{excel_stage}</section>
</div>
</div>'''


def trust_act(guide):
    metrics = (
        ('0 字节', '文档与截图上传云端'),
        ('100%', '离线识字、识表与译表'),
        ('3 层', '按需校验增量更新'),
        ('MIT', '自有代码开源可审计'),
    )
    strip = ''.join(
        f'<div class="metric-item"><span class="metric-val">{val}</span><span class="metric-label">{label}</span></div>'
        for val, label in metrics
    )
    return f'''<section id="trust" class="act-trust">
<div class="container">
<div class="trust-hero reveal">
<h2>轻如 Snipaste，深如 DataSnipper。</h2>
<p>该算的数，导出就能直接求和；该留的痕迹，绝不替原件掩饰。</p>
</div>
<div class="metrics-strip reveal" aria-label="核心工程指标">{strip}</div>
<div id="settings" class="security-section reveal">
<div class="section-head">
<h2>轻装离线，按需生长。</h2>
<p>主程序开箱自带离线识字、识表与本地词典；可选翻译包与后续更新只在你主动点击时发生。</p>
<a class="inline-more" href="{guide}#settings">{icon("description")}查看设置与增量更新细节 →</a>
</div>
<div class="security-demos">
<article class="optical-item">
{stage('memory')}
<div class="optical-meta">
<h3>翻译包按需加载，闲置 5 分钟自动释放内存</h3>
<p>双入口共享本机 <code>127.0.0.1</code> 推理服务，空闲 5 分钟自动回收内存，不常驻拖慢电脑。</p>
</div>
</article>
<article class="optical-item">
{stage('update')}
<div class="optical-meta">
<h3>分层增量更新，只下有改动的部分</h3>
<p>检查更新预览变化层与体积，全程校验 SHA-256，稳妥保留个人配置与离线翻译包。</p>
</div>
</article>
</div>
</div>
</div>
</section>'''


def finale_act(edition):
    return f'''<section class="act-finale" aria-label="获取 GridStruct">
<div class="container reveal">
<div class="dual-cards">
<div class="dl-card dl-card--primary">
<h3>Windows 安装包（免管理员）</h3>
<p>一键装入本机非同步目录并自动建好开始菜单快捷方式；原地升级与卸载均保留 <code>user-data/</code> 配置与翻译包。</p>
<a href="{edition.installer}" class="dl-btn dl-btn--installer" download{edition.download_marker}>{icon("download")}下载安装包（免管理员）</a>
</div>
<div class="dl-card">
<h3>便携版（ZIP）</h3>
<p>解压到非 OneDrive 本地目录即可双击运行，无需安装、随身携带不留痕迹，办公受限网络与 U 盘兼容性最好。</p>
<a href="{DOWNLOAD_URL}" class="dl-btn dl-btn--portable" download{edition.download_marker}>{icon("download")}下载便携版（ZIP）</a>
</div>
</div>
</div>
</section>'''


def render_home(edition, guide_href):
    guide = page_href(guide_href)
    nav = [
        ('#capture', '极速层'),
        ('#desktop', '核心能力'),
        ('#workbench', '工作台'),
        ('#excel', '数值诚实'),
        ('#trust', '离线安全'),
        (guide, f'{icon("description")}使用说明'),
    ]
    main = ''.join((
        hero(edition),
        capture_act(guide),
        showroom_act(guide),
        trust_act(guide),
        finale_act(edition),
    ))
    return edition.document('home', 'GridStruct', nav, guide, main, theme='dark', extra_css=hero_backdrop_css())
