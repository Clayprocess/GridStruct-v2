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
<div class="bar bottom">{icons('rotate-ccw eraser scan')}<span>{icons('minus')} 165% {icons('plus')}</span></div></div>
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
<span class="elapsed">空闲 300 s</span></div></div></div>'''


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
            (0, 'Alt+1　冻结桌面，悬停吸附表格'), (2300, 'Shift+WASD　对应边内收 1 像素'),
            (4100, '双击边框　去掉多余白边'), (6100, '二维码离线解码　点击复制内容'))),
        ('redact', '标注与智能脱敏', redact, 7300, (
            (0, '聚光灯框亮重点，添加序号'), (2900, '展开第 4 组，选择智能脱敏'),
            (5300, '纯色遮盖敏感内容，分享前逐处检查'))),
        ('roll', '长截图与录屏', longshot, 8100, (
            (0, 'L　向下滚动续拼，固定栏只留一次'), (2950, 'Alt+4　另选区域，倒计时 3 秒'),
            (6700, 'Enter　停止录制，保存无声 MP4 或 GIF'))),
    ),
    'pin': (
        ('pin', '贴图拖选求和', pin, 4370, (
            (0, 'Shift　拖选同一张表的多格金额'), (3900, '点击求和，复制到剪贴板'),
            (6500, '混选金额与百分数，只显示计数'), (8100, 'Shift + 双击　折为缩略图'))),
    ),
    'words': (
        ('ocr', '快捷识别', translate, 3900, (
            (0, 'O　打开快捷识别卡，波浪线提示低置信字'), (2750, '悬停 350 毫秒，查本地词典'),
            (5300, '点击翻译，就地查看参考译文'))),
        ('selection', '划词翻译', lambda: translate(True), 7600, (
            (0, '在其他应用里选中文字'), (2400, '按 Alt+T，或点击已开启的翻译圆标'),
            (4900, '中英离线互译，复制前核对数字'))),
    ),
    'workbench': (
        ('scan', '去红蓝章与纠偏', scan, 3700, (
            (0, '扫描页　检测倾斜和局部红蓝印章'), (2400, 'Ctrl+Alt+D　估角纠偏'),
            (4600, '局部去章，保留红字负数与彩色表头'))),
        ('review', 'F8 / Ctrl+Enter 逐格核对', desk, 2900, (
            (0, 'F8　定位本表下一处待核格'), (2100, '对照左侧原图，将 9G.00 改为 96.00'),
            (4750, 'Ctrl+Enter　提交并核平本表'), (7150, '本表核完，继续核对下一页'))),
        ('join', '跨页续表与对照译表', lambda: desk(True), 8780, (
            (0, '按列对齐，去掉重复表头'), (3200, '如有新增列或匹配冲突，保留分表'),
            (5100, 'Ctrl+3　展开只读对照译表'))),
    ),
    'grid': (
        ('grid', '调整网格', adjust, 5340, (
            (0, 'R　框选表格'), (1800, 'H / V　加横线或竖线，D 删线'),
            (3880, 'Ctrl + 方向键选线，再按方向键微调 1 px'), (6370, 'M 合并，U 拆分，按已有文字重新分格'))),
    ),
    'freeze': (
        ('freeze', '冻结与部分导出', freeze, 4280, (
            (0, '拖动分界柄，冻结首行、首列'), (3280, '统一金额，预览后再应用'),
            (5740, '失败页单独重试，其他页不受影响'), (7390, '确认跳过失败页，导出已完成部分'))),
    ),
    'excel': (
        ('negative', '括号金额，按负数求和', lambda: workbook('negative'), 5260, (
            (0, '识别会计括号'), (2450, '写入真正的负数'), (4750, '在 Excel 中直接求和'))),
        ('account', '长账号，一位也不丢', lambda: workbook('account'), 5360, (
            (0, '18 位账号，开头有两个零'), (2450, '写为文本，避免精度损失'), (4750, '前导零与尾号都保留'))),
        ('notes', '公式不执行，差额有记录', lambda: workbook('notes'), 7600, (
            (0, '检查疑似公式文本'), (2450, '仅写入文字，不作为公式运行'), (5350, '确认原件，不代表差额消失'))),
    ),
    'memory': (
        ('memory', '本机推理', memory, 8370, (
            (0, '文档、OCR 和译文只在本机处理'), (2900, '两入口共用本地翻译服务'), (5850, '空闲 300 秒，释放模型内存'))),
    ),
    'update': (
        ('update', '分层增量更新', update, 6800, (
            (0, '按内容摘要比较三层'), (2120, '本次只有 app 变化，下载这一层的 ZIP'), (5440, '校验大小与 SHA-256，保留本机数据'))),
    ),
}


STEPS = {
    'crop': '按 <kbd>Alt+1</kbd> 冻结桌面，沿表格拖选。<kbd>WASD</kbd> 移动，<kbd>Shift+WASD</kbd> 内收对应边。双击边框去白边，双击框内复制。',
    'redact': '按 <kbd>1</kbd> 到 <kbd>7</kbd> 选标注工具。在第 4 组下拉菜单里点「智能脱敏」，用纯色遮盖敏感内容，分享前逐处检查。',
    'roll': '按 <kbd>L</kbd> 开始长截图，可改为自动滚动。录屏用 <kbd>Alt+4</kbd> 另选区域，倒计时后开始，保存为无声 MP4 或 GIF。',
    'negative': '可明确解析的会计括号和负号都按负数写入。千分位、小数位和百分比保留显示格式，金额可以直接求和。',
    'account': '未明确为数值时，12 位起按文本保护。明确数值列可写入安全的 12–15 位整数；超过 15 位或有前导零，仍按文本保存。',
    'notes': '疑似公式只写文字。确认过但仍不平的合计继续保留红底和批注；选择溯源版，还能看到来源页码和改前、改后文字。',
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
