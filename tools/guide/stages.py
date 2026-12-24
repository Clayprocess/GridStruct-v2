"""指南中的合成样张。纸面、识别结果和对照译表共用同一份明细。"""

from base64 import b64encode


ICONS = """download arrow-up-right rotate-ccw pin copy lock circle-check x check
square pencil checkerboard arrow-right circle-number scan-text save-as chevron-down
blur mosaic-pixel mosaic-solid record longshot table languages folder-open settings
minus plus export scan eraser""".split()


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
{icons('square pencil arrow-right checkerboard chevron-down circle-number')}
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
<div class="field">收款账号<span class="private">0012 8490 1283 9481 02</span></div>
<div class="field">付款金额<span class="private">¥ 1,856.00</span></div>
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
<div class="copied">{icons('check')} 已复制</div></div><div class="mixed lift">计数 4</div></div>'''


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
            pages.append(f'<div class="page">第 {n} 页{grid(rows, "cash")}</div>')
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


def workbook(notes=False):
    raw = (('调整金额', '(1,234.50)'), ('收款账号', '001284901283948102'), ('附言', '=CMD(...)'), ('原件合计', '1,580.00'))
    labels = ('数值', '文本', '文本', '合计不符')
    rows = [('', 'A', 'B')]
    for n, (label, value) in enumerate(raw, 1):
        if n == 1:
            value = '-1234.50'
        rows.append((n, f'<span>{value}</span>', labels[n - 1]))
    note = '第 2 页 · 合计不符。原件 1,580.00，明细合计 1,856.00。已确认原件。' if notes else '已确认，仍保留合计不符批注。'
    return f'''<div class="comparison"><div class="report lift"><div class="surround">原始凭证<span>第 2 页</span></div>
{grid(raw, 'raw')}</div><div class="book lift"><div class="bar">{icons('table')} 付款明细.xlsx<span>{icons('lock')} 保护文本</span></div>
{grid(rows, 'exported')}<div class="bar formula">{icons('circle-check')} =SUM(A1) <span>−1,234.50</span></div>
<div class="comment lift">{note}</div></div></div>'''


# 每段字幕标出起始毫秒。减少动态效果时停在有代表性的帧，仍可手动播放。
STAGES = {
    'capture': (
        ('crop', '精准框选与微调', capture, 7200, (
            (0, 'Alt+1　冻结桌面，悬停吸附表格'), (2300, 'Shift+WASD　对应边内收 1 像素'),
            (4100, '双击边框　去掉多余白边'), (6100, '二维码离线解码　点击复制内容'))),
        ('redact', '标注与智能脱敏', redact, 7300, (
            (0, '聚光灯框亮重点，添加序号'), (2900, '展开第 4 组，选择智能脱敏'),
            (5300, '纯色遮盖敏感内容，分享前逐处检查'))),
        ('roll', '长截图与录屏', longshot, 8100, (
            (0, 'L　向下滚动续拼，固定栏只留一次'), (3500, 'Alt+4　另选区域，倒计时 3 秒'),
            (6700, 'Enter　停止录制，保存无声 MP4 或 GIF'))),
    ),
    'desktop': (
        ('pin', '贴图拖选求和', pin, 4700, (
            (0, 'Shift　拖选同一张表的多格金额'), (3900, '点击求和，复制到剪贴板'),
            (7100, '若混选金额与百分数，只显示计数'))),
        ('ocr', '快捷 OCR 与词典', translate, 3900, (
            (0, 'O　打开快捷识别卡，波浪线提示低置信字'), (2750, '悬停 350 毫秒，查本地词典'),
            (5300, '点击翻译，就地查看参考译文'))),
        ('selection', '系统划词翻译', lambda: translate(True), 7600, (
            (0, '在其他应用里选中文字'), (2400, '按 Alt+T，或点击已开启的翻译圆标'),
            (4900, '中英离线互译，复制前核对数字'))),
    ),
    'workbench': (
        ('scan', '去红蓝章与纠偏', scan, 3700, (
            (0, '扫描页　检测倾斜和局部红蓝印章'), (2400, 'Ctrl+Alt+D　估角纠偏'),
            (4600, '局部去章，保留红字负数与彩色表头'))),
        ('review', 'F8 / Ctrl+Enter 核对闭环', desk, 2900, (
            (0, 'F8　定位本表下一处待核格'), (2100, '对照左侧原图，将 9G.00 改为 96.00'),
            (4750, 'Ctrl+Enter　提交并核平本表'), (7150, '本表核完，继续核对下一页'))),
        ('join', '跨页续表与对照译表', lambda: desk(True), 7300, (
            (0, '按列对齐，去掉重复表头'), (3200, '如有新增列或匹配冲突，保留分表'),
            (5100, 'Ctrl+3　展开只读对照译表'))),
    ),
    'excel': (
        ('export', '数值与文本', workbook, 7400, (
            (0, '会计括号转为负数，可直接求和'), (2200, '长账号写为文本，前导零逐位保留'),
            (4350, '疑似公式仅存文字，不执行'), (6550, '原件合计不符，保留红底和批注'))),
        ('notes', '溯源批注', lambda: workbook(True), 7200, (
            (0, '选择附带溯源批注的工作簿'), (3000, '查看来源页码，回到原件核对'),
            (6150, '确认原件，不代表差额消失'))),
    ),
}


def stage(chapter):
    buttons, scenes = [], []
    for i, (name, title, render, poster, cues) in enumerate(STAGES[chapter]):
        buttons.append(f'<button aria-pressed="{str(i == 0).lower()}">{title}</button>')
        captions = ''.join(f'<span data-at="{ms}">{caption}</span>' for ms, caption in cues)
        description = '。'.join(caption for _, caption in cues)
        scenes.append(f'''<div class="sequence" data-mode="{name}" data-poster="{poster}"
role="img" aria-label="{description}"{' hidden' if i else ''}>
<div class="art">{render()}<i class="pointer">{'<span class="drag-key">Shift</span>' if name == 'pin' else ''}</i></div>
<div class="captions">{captions}</div></div>''')
    return f'''<div class="stage" role="group" aria-label="操作演示">
<div class="modes">{''.join(buttons)}</div><div class="cinema">{''.join(scenes)}
<div class="playback"><button class="transport" aria-label="暂停"></button>
<button class="restart" aria-label="重播">{icons('rotate-ccw')}</button></div></div></div>'''
