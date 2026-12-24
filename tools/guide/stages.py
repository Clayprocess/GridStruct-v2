"""指南中的合成样张。纸面、识别结果和对照译表共用同一份明细。"""

from base64 import b64encode


ICONS = """download arrow-up-right rotate-ccw pin copy lock circle-check x check
square pencil checkerboard arrow-right circle-number scan-text save-as chevron-down
blur mosaic-pixel mosaic-solid record longshot table languages folder-open settings
minus plus export scan eraser memory-release table-cells-merge table-rows-split
table-columns-split type description square-dashed""".split()


def icon_styles(directory):
    # 与桌面共用图标。按文本读取以消除不同签出平台的换行差异。
    rules = []
    for name in ICONS:
        svg = (directory / f"{name}.svg").read_text(encoding="utf-8")
        data = b64encode(svg.encode()).decode()
        rules.append(f'.icon.{name} {{ mask-image: url(data:image/svg+xml;base64,{data}) }}')
    return '\n'.join(rules)


def icons(names):
    return ''.join(f'<i class="icon {name}"></i>' for name in names.split())


def grid(rows, kind):
    body = ''.join('<tr>' + ''.join(f'<td>{cell}</td>' for cell in row) + '</tr>' for row in rows)
    return f'<table class="{kind}"><tbody>{body}</tbody></table>'


CASH = (
    ('项目', '本期余额', '上期余额'), ('银行活期存款', '998,400.00', '904,740.00'),
    ('库存现金', '6,250.00', '5,800.00'), ('短期存款', '280,000.00', '210,000.00'),
    ('合计', '1,284,650.00', '1,120,540.00'),
)


def toolbar():
    return f'''<div class="tools bar lift"><i class="grip"></i>
{icons('square pencil arrow-right checkerboard chevron-down type circle-number eraser')}
<b></b>{icons('longshot record scan-text table pin save-as x copy')}</div>'''


def capture():
    return f'''<div class="report">
<div class="surround">财务报表附注<span>2026 年度</span></div>
<div class="target"><div class="report-title">四、现金及现金等价物<canvas width="25" height="25"></canvas></div>
{grid(CASH, 'cash')}<div class="marquee"><span>864 × 416</span>{'<i></i>' * 4}</div></div>
<div class="surround">五、应收账款<span>单位：元</span></div>
<div class="decoded bar lift">二维码　GS-2026 {icons('copy')}</div>{toolbar()}</div>'''


def redact():
    return f'''<div class="redaction"><div class="report">
<div class="surround">付款申请单<span>2026 / 12 / 31</span></div>
<div class="report-title">办公用品采购</div>
<div class="field">收款人<span>青禾文具商行</span></div>
<div class="field">收款账号<span class="private">0012 8490 1283 9481 02<i></i></span></div>
<div class="field">付款金额<span class="private">¥ 1,856.00<i></i></span></div>
<div class="spot"><b>1</b>付款方式　　银行转账</div></div>
{toolbar()}<div class="choices bar lift">{icons('checkerboard')} 智能脱敏 <b></b>
{icons('blur mosaic-pixel')}<span>{icons('mosaic-solid')}纯色遮盖</span></div></div>'''


def longshot():
    rows = [(f'12 / {i:02d}', name, amount) for i, (name, _, amount) in enumerate(CASH[1:4] * 4, 1)]
    return f'''<div class="roll lift"><div class="bar">{icons('longshot')} 银行日记账<span>2026 年 12 月</span></div>
<div class="scroll-area">{grid(rows, 'cash')}</div>
<div class="counter">{' '.join(f'<span>{n}</span>' for n in '321')}</div>
<div class="bar strip"><div class="recording">{icons('record')} 录制区域</div>
<div class="formats">MP4　 /　 GIF　 {icons('save-as')} 保存</div></div></div>'''


def pin():
    return f'''<div class="pinned report lift"><div class="surround">财务报表附注<span>2026 / 12</span></div>
<div class="report-title">现金及现金等价物{icons('pin')}</div>{grid((*CASH[:4], ('同比增长', '14.65%', '8.20%')), 'cash')}
<div class="stats partial bar lift">计数 2　·　求和 1,004,650.00　·　均值 502,325.00</div>
<div class="stats complete bar lift"><span>计数 3</span> · <span class="sum">求和 1,284,650.00</span> · <span>均值 428,216.67</span>
<div class="copied">{icons('check')} 已复制</div></div><div class="mixed lift">计数 4</div></div>
<div class="thumbnail lift">{icons('pin')} Shift + 双击　展开原图</div>'''


SOURCE = 'EBITDA increased by 12.8% compared with the prior year.'
TARGET = '与上年相比，息税折旧摊销前利润增长了 12.8%。'


def translate(selection=False):
    if selection:
        result = f'<div class="bar">{icons("languages")} 自动检测　→　简体中文<span>{icons("copy x")}</span></div>{SOURCE}'
    else:
        result = f'''<div class="bar"><em>智能分段 {icons('chevron-down')}</em> <em>{icons('languages')}翻译</em>
<span>{icons('table')} <em class="blue">{icons('copy')}复制全文</em></span></div>
<small>待核对 1 处　　 下一处 (F8)</small>
<strong>EBITDA</strong> increased by 12.<mark>8</mark>% compared with the prior year.
<div class="definition lift">EBITDA<small>息税折旧摊销前利润</small></div>'''
    return f'''<div class="translation-demo"><div class="report"><div class="surround">Annual report<span>2026</span></div>
<div class="report-title">Operating results</div><div class="english">{SOURCE}</div>
<div class="badge lift">{icons('languages')}</div></div>
<div class="ocr lift">{result}<div class="translation"><small>参考译文　·　简体中文</small>
<div class="stream">{TARGET}</div></div></div></div>'''


def scan():
    rows = (('项目', '本期发生额', '上期发生额'), ('营业收入', '126,540.00', '110,250.00'),
            ('营业成本', '82,621.00', '74,300.00'), ('资产减值损失', '<strong>−1,234.50</strong>', '−830.00'),
            ('其他收益', '1,890.00', '500.00'), ('营业利润', '44,574.50', '35,620.00'))
    return f'''<div class="scan-sheet report lift"><div class="surround">合并利润表<span>单位：人民币元</span></div>
{grid(rows, 'cash')}<div class="seal">财务专用章<small>核　讫</small></div>
<div class="seal red">已复核<small>2026.12</small></div></div>
<div class="clean bar lift">{icons('eraser')} 去印章　<b></b> {icons('scan')} 纠偏</div>'''


ITEMS = (
    ('精装书', 'Books', 36, 18), ('复印纸', 'Paper', 20, 24), ('文件夹', 'Folders', 40, 6.5),
    ('邮袋', 'Mail bags', 80, 1.2), ('签字笔', 'Gel pens', 24, 3.5), ('记号笔', 'Markers', 12, 9),
    ('标签带', 'Labels', 15, 12),
)
TOTAL = sum(qty * price for _, _, qty, price in ITEMS)


def ledger(kind, join):
    translated = kind == 'translated'
    header = ('品名', '数量', '单价', '金额') if translated else ('Item', 'Qty', 'Price', 'Total')
    rows = [header]
    for cn, en, qty, price in ITEMS:
        value = f'{qty * price:,.2f}'
        if cn == '邮袋' and kind != 'original' and not join:
            value += '<mark>9G.00</mark>'
        rows.append((cn if translated else en, qty, f'{price:.2f}', value))
    rows.append(('合计' if translated else 'Total', '', '', f'{TOTAL:,.2f}'))
    if kind != 'original':
        rows = [('', 'A', 'B', 'C', 'D'), *((i, *row) for i, row in enumerate(rows, 1))]
    return grid(rows, f'ledger {kind}')


def desk(join=False):
    if join:
        status = '<span class="connected">已接上一页</span>'
        summary = f'<span class="after">求和 {TOTAL:,.2f}</span>'
        pages = []
        for n, page in enumerate((ITEMS[:4], ITEMS[4:]), 1):
            rows = [('Item', 'Qty', 'Price', 'Total'), *((en, qty, price, f'{qty * price:.2f}') for _, en, qty, price in page)]
            pages.append(f'<div class="page">第 {n} 页　 单位 / 币种：元 / CNY{grid(rows, "cash")}</div>')
        source = ''.join(pages) + '<div class="conflict lift">列冲突时分表，不按位置硬拼</div>'
    else:
        status = '<span class="review">待核对 1 处</span><span class="verified">本表已核平</span>'
        summary = f'<span class="before">求和 {TOTAL - 96:,.2f}</span><span class="after">求和 {TOTAL:,.2f}</span>'
        source = ledger('original', join)
    next_page = '' if join else f'''<div class="next-page lift"><div class="bar">办公用品.pdf · 第 2 页<span>待核对 1 处</span></div>
{grid([('品名', '数量', '单价', '金额'), ('笔记本', 30, '12.00', '<mark>36O.00</mark>')], 'cash')}</div>'''
    return f'''<div class="workbench lift"><div class="bar titlebar">GridStruct-V2 {icons('folder-open settings')}
<em>原图</em><em>结果</em><em>译文</em><span>{icons('minus square x')}</span></div>
<div class="pane pdf"><div class="bar">{icons('folder-open')} 办公用品.pdf <span>1　/　2</span></div>
<div class="viewport">{source}</div>
<div class="bar bottom">{icons('rotate-ccw eraser scan')}<span>{icons('minus')} 适合窗口 {icons('plus')}</span></div></div>
<div class="pane sheet-pane"><div class="bar">文档 <em>{icons('table')}表格</em><div class="status">{status}</div>
<span>{icons('arrow-right circle-check')}</span></div>
{ledger('results', join)}<div class="bar bottom"><div class="status">
{summary}</div>
<span>{icons('export')}<em class="blue">{icons('copy')}复制表格</em></span></div></div>
<div class="pane parallel"><div class="bar">参考译文<span>HY-MT3 {icons('chevron-down x')}</span></div>
{ledger('translated', join)}<div class="bar bottom"><span><em>{icons('copy')}复制译表</em></span></div></div>{next_page}</div>'''


def adjust():
    return f'''<div class="draft report"><div class="surround">合并现金流量表<span>单位：元</span></div>
<div class="region">{grid(CASH, 'cash')}<div class="marquee">{'<i></i>' * 4}</div>
<i class="horizontal"></i><i class="vertical"><span>+1 px</span></i><div class="merge">项目　本期余额</div></div>
<div class="bar lift rulers">{icons('square-dashed')} R <b></b> {icons('table-rows-split')} H
{icons('table-columns-split')} V {icons('eraser')} D <b></b> {icons('table-cells-merge')} M / U</div></div>'''


def freeze():
    rows = [('', 'A', 'B', 'C'), ('1', '项目', '本期金额', '上期金额')]
    for i, (item, now, then) in enumerate((('设备', 23800, 30000), ('材料', 8540, 9600), ('运输', 810, 960)), 2):
        rows.append((i, item, *(f'¥{amount:,}<span class="decimal">.00</span>' for amount in (now, then))))
    return f'''<div class="frozen lift"><div class="bar">{icons('table')} 采购明细 <span><em>统一金额</em>{icons('chevron-down')}</span></div>
<div class="region">{grid(rows, 'exported')}<i class="freeze-x"></i><i class="freeze-y"></i></div>
<div class="bar pages">第 1 / 3 页 <span>第 2 页失败　<em>重试此页</em></span></div>
<div class="preview bar lift">统一金额　¥23,800.00 <span><em class="blue">应用</em></span></div>
<div class="partial-export lift"><div>导出已完成部分（2 页）</div>跳过失败的第 2 页？<em>确认</em></div>
<div class="saved bar lift">{icons('circle-check')} 部分（已完成2页，共3页）.xlsx</div></div>'''


def workbook(mode):
    example = {
        'negative': ('调整金额', '(1,234.50)', '-1234.50', '数值', '直接求和', '=SUM(B2)　−1,234.50'),
        'account': ('收款账号', '001284901283948102', '001284901283948102', '文本', '逐位保留', '18 位　·　前导零保留'),
        'notes': ('附言', '=CMD(...)', '=CMD(...)', '文本', '不执行', '已确认原件，仍保留差额批注'),
    }
    label, raw, value, kind, title, hint = example[mode]
    rows = [('', 'A', 'B', 'C'), ('1', '字段', '内容', '类型'), ('2', label, f'<span>{value}</span>', kind)]
    if mode == 'notes':
        rows.append(('3', '原件合计', '1,580.00', '合计不符'))
    return f'''<div class="comparison"><div class="report lift"><div class="surround">原始凭证<span>第 2 页</span></div>
<div class="field">{label}<span>{raw}</span></div></div>
<div class="book lift"><div class="bar">{icons('table')} 付款明细.xlsx<span>{icons('lock' if kind == '文本' else 'circle-check')} {title}</span></div>
{grid(rows, 'exported')}<div class="bar formula">{icons('circle-check')} {hint}</div>
<div class="comment lift">第 2 页 · 原件 1,580.00，明细合计 1,856.00</div></div></div>'''


def memory():
    return f'''<div class="local"><div class="boundary"><div class="chip">{icons('lock')}</div></div>
<div class="endpoints bar">{icons('description scan-text languages')}</div>
<div class="meter lift"><div class="bar">Hy-MT3 <span>127.0.0.1</span></div>
<div class="usage"><i></i></div><div class="bar">{icons('memory-release')}
<div class="status"><span class="idle">模型驻留内存</span><span class="release">已释放模型内存</span></div>
<span class="elapsed">空闲 5 分钟</span></div></div></div>'''


def update():
    layers = ''.join(f'<div class="layer bar lift">{icons(icon)}<div>{name}<small>{title}</small></div>'
                     f'<span>{state}</span></div>' for icon, name, title, state in (
                         ('table', 'app', '程序与界面', '<i class="progress"></i><i class="icon check"></i>'),
                         ('scan-text', 'models', '识别模型', '未变动'), ('settings', 'runtime', '共享运行库', '未变动')))
    return f'''<div class="package">{layers}<div class="safe bar">{icons('lock')} user-data　/　离线翻译包</div>
<div class="verified bar lift">{icons('circle-check')} app 层 ZIP　 SHA-256 已核验</div></div>'''


# 字幕与静帧位置以一个周期的万分比表示。减少动态效果时停在静帧，仍可手动播放。
STAGES = {
    'capture': (
        ('crop', '精准框选与微调', capture, 7200, (
            (0, '按 Alt+1 定格画面，移到表格上落框'), (2300, '按 Shift+W，把上边缘往里收 1 像素'),
            (4100, '双击边框，裁掉多余白边'), (6100, '二维码已在本机解码，点一下复制这串文字'))),
        ('redact', '克制标注与智能脱敏', redact, 7300, (
            (0, '用聚光灯标出重点，再加上序号'), (2900, '点开第 4 组的小箭头，选「智能脱敏」'),
            (5300, '用纯色盖住账号和金额，发出前逐处检查'))),
        ('roll', '长截图与区域录屏', longshot, 8100, (
            (0, '按 L 后往下滚，接着上一屏往下拼'), (2950, '按 Alt+4 另选录制区域，倒计时 3 秒'),
            (6700, '按 Enter 停录，保存无声 MP4 或转成 GIF'))),
    ),
    'pin': (
        ('pin', '贴图拖选求和', pin, 4370, (
            (0, '按住 Shift，拖选要核对的几笔金额'), (3900, '点一下「求和」，复制这三笔的合计'),
            (6500, '选区里还有百分数，就只计数、不相加'), (8100, '按住 Shift 双击，收成缩略图'))),
    ),
    'words': (
        ('ocr', '快捷识别', translate, 3900, (
            (0, '按 O 识字，留意波浪线下的数字'), (2750, '在 EBITDA 上停 350 毫秒，查看释义'),
            (5300, '点「翻译」，对照原句看译文'))),
        ('selection', '划词翻译', lambda: translate(True), 7600, (
            (0, '在其他软件里选中这句英文'), (2400, '按 Alt+T，或点已启用的翻译图标'),
            (4900, '复制译文前，核对一下增长率'))),
    ),
    'workbench': (
        ('scan', '去红蓝章与纠偏', scan, 3700, (
            (0, '先看扫描页有没有歪斜、盖章'), (2400, '按 Ctrl+Alt+D，自动估算角度并扶正'),
            (4600, '局部去章后，再核对红字负数和彩色表头'))),
        ('review', 'F8 / Ctrl+Enter 逐格核对', desk, 2900, (
            (0, '按 F8，跳到这张表的下一处待核格'), (2100, '对照原图，把 9G.00 改成 96.00'),
            (4750, '按 Ctrl+Enter 提交，这张表的金额对上了'), (7150, '本表核完，接着核对下一页的金额'))),
        ('join', '跨页续表与对照译表', lambda: desk(True), 8780, (
            (0, '两页逐列对齐，重复的表头只留一行'), (3200, '遇到新增列或对不上的表头，分表保留'),
            (5100, '按 Ctrl+3，展开译表对照品名和金额'))),
    ),
    'grid': (
        ('grid', '调整网格', adjust, 5340, (
            (0, '在原图上按 R，框住要取的表格'), (1800, 'H 补横线，V 补竖线，D 删掉多余的线'),
            (3880, 'Ctrl 加方向键选线，再按方向键挪 1 像素'), (6370, '选中相邻格，按 M 合并，按 U 拆开'))),
    ),
    'freeze': (
        ('freeze', '冻结与部分导出', freeze, 4280, (
            (0, '从左上角向下、向右拖，固定首行和首列'), (3280, '点「统一金额」，预览无误再应用'),
            (5740, '只重试第 2 页，其他页的修改不受影响'), (7390, '也可以确认跳过第 2 页，先导出其余两页'))),
    ),
    'excel': (
        ('negative', '括号负数，导出即能直接求和', lambda: workbook('negative'), 5260, (
            (0, '凭证上，这笔调整款用括号表示负数'), (2450, '导出时按负数写入单元格'), (4750, '直接用 SUM 求和，这笔款会扣减'))),
        ('account', '长账号与前导零，一位也不丢失', lambda: workbook('account'), 5360, (
            (0, '这串 18 位账号以两个零开头'), (2450, '按文本写入，避免 Excel 舍入末几位'), (4750, '对照原件，开头的零和尾号都在'))),
        ('notes', '公式不静默执行，错数合计绝不洗白', lambda: workbook('notes'), 7600, (
            (0, '附言以等号开头，看起来像公式'), (2450, '原样写成文字，打开工作簿也不会执行'), (5350, '原件合计有误，确认后仍保留红底和批注'))),
    ),
    'memory': (
        ('memory', '本机推理', memory, 8370, (
            (0, '在本机识别原文、生成译文'), (2900, '托盘版和文档版共用同一个翻译服务'), (5850, '空闲 5 分钟，自动释放内存'))),
    ),
    'update': (
        ('update', '分层增量更新', update, 6800, (
            (0, '逐层比对程序、识别模型和运行库'), (2120, '这次只改了程序，就只下程序包'), (5440, '核对大小和 SHA-256，保留设置与翻译包'))),
    ),
}


STEPS = {
    'crop': '按下 <kbd>Alt+1</kbd> 冻结当前画面，光标自动贴合窗口或表格边缘。<kbd>WASD</kbd> 平移选框，<kbd>Shift+WASD</kbd> 按像素内收，双击边框自动裁净白边，双击框内直接带走。',
    'redact': '数字键 <kbd>1</kbd> 至 <kbd>7</kbd> 切换全套标注工具；发给他人前，在第 4 组下拉里点一下「智能脱敏」，用不可还原的纯色盖住账号与金额，再逐处目检确认。',
    'roll': '选区上按 <kbd>L</kbd> 顺滑拼接长页面，自动避开固定栏重影；需要演示操作时按 <kbd>Alt+4</kbd> 划定区域，三秒倒计时后录成清爽的无声 MP4 或 GIF。',
    'negative': '会计括号与负号自动转为真负数写入，完整保留千分位、小数位与百分比显示格式——无需二次清洗，在 Excel 里直接 SUM。',
    'account': '未明确为数值的长串数字从 12 位起默认按文本保护；明确数值列可精准写入 12–15 位整数，超过 15 位或带前导零一律回退文本，杜绝科学计数失真。',
    'notes': '疑似公式内容按纯文本拦截；即便人工确认过，原件本身算错的合计在导出后依然保留红底与批注；勾选溯源版还可附带来源页码与修改前后文字。',
}


def stage(chapter, heading='', intro=''):
    buttons, scenes = [], []
    for i, (name, title, render, poster, cues) in enumerate(STAGES[chapter]):
        button = f'<button aria-pressed="{str(i == 0).lower()}" aria-controls="scene-{name}">{title}</button>'
        if heading:
            button = f'<div class="step">{button}<div><p>{STEPS[name]}</p></div></div>'
        buttons.append(button)
        captions = ''.join(f'<span data-at="{at}">{caption}</span>' for at, caption in cues)
        description = '。'.join(caption for _, caption in cues)
        scenes.append(f'''<div class="sequence" id="scene-{name}" data-mode="{name}" data-poster="{poster}"
role="img" aria-label="{description}"{' hidden' if i else ''}>
<div class="art">{render()}<i class="pointer">{'<span class="drag-key">Shift</span>' if name == 'pin' else ''}</i></div>
<div class="captions">{captions}</div></div>''')
    modes = f'<div class="modes">{"".join(buttons)}</div>' if len(buttons) > 1 else ''
    label = heading or '、'.join(scene[1] for scene in STAGES[chapter])
    if heading:
        modes = f'<div class="steps"><h2>{heading}</h2><p>{intro}</p>{modes}</div>'
    return f'''<div class="stage" data-stage="{chapter}" role="group" aria-label="{label}演示">
{modes}<div class="cinema"><div class="depth" aria-hidden="true"></div>{''.join(scenes)}
<div class="playback"><button class="transport" aria-label="暂停">
<svg class="ring" aria-hidden="true" viewBox="0 0 40 40"><circle cx="20" cy="20" r="19" pathLength="100"/></svg></button>
<button class="restart" aria-label="重播">{icons('rotate-ccw')}</button></div></div></div>'''
