"""生成独立中文使用指南。发布环境只需 Python 标准库，不加载 Qt 或网络资源。"""

import argparse
from html import escape
from pathlib import Path
import re
from runpy import run_path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.guide.shortcuts import SHORTCUTS, TOOLS, TRAY
from tools.guide.stages import icon_styles, stage

ASSETS = ROOT / "tools/guide"
BASE_URL = "https://downloads.clayclay.cc/stable"
PROJECT = "https://github.com/Clayprocess/GridStruct-v2"
POLICY = f"{PROJECT}/blob/master/docs/CODE_SIGNING_POLICY.md"
VERSION_RE = re.compile(r"[0-9]+(?:\.[0-9]+){0,2}")
# 地址还要能直接粘贴进 PowerShell 和 curl（不能有通配、参数、变量或管道）。
HOST_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
BASE_RE = re.compile(rf"https://{HOST_LABEL}(?:\.{HOST_LABEL})*(?:/[a-z0-9._~-]+)*", re.ASCII | re.I)


def default_version():
    text = (ROOT / "settings/dialog.py").read_text(encoding="utf-8")
    match = re.search(r'^_VERSION = "(.+)"', text, re.MULTILINE)
    if not match:
        raise ValueError("无法从 settings/dialog.py 读取 _VERSION")
    return match.group(1)


def portable_url(version, base_url=BASE_URL):
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        raise ValueError(f"无效版本号：{version!r}")
    base = base_url.rstrip("/") if isinstance(base_url, str) else ""
    if not BASE_RE.fullmatch(base) or any(part in (".", "..") for part in base.split("/")):
        raise ValueError(f"无效下载地址前缀：{base_url!r}")
    return f"{base}/GridStruct-V2-v{version}-portable.zip"


def stylesheet():
    # styles 包入口会导入 Qt，单独读取纯数据文件以便在发布机上无依赖构建。
    palette = run_path(str(ROOT / "styles/tokens.py"))["GUIDE_MERCURY"]
    colors = " ".join(f"--{name}: {value};" for name, value in palette.items())
    return "\n".join((f":root {{ {colors} }}", icon_styles(ROOT / "assets/icons"),
                      (ASSETS / "style.css").read_text(encoding="utf-8")))


BRAND = '''<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 256 256" aria-hidden="true"><g fill="currentColor">
<rect x="12" y="12" width="52" height="52" rx="15.6"/><rect x="74.5" y="14.5" width="47" height="47" rx="14.1"/>
<rect x="137" y="17" width="42" height="42" rx="12.6"/><rect x="199.5" y="19.5" width="37" height="37" rx="11.1"/>
<rect x="14.5" y="74.5" width="47" height="47" rx="14.1"/><rect x="77" y="77" width="42" height="42" rx="12.6"/>
<rect x="139.5" y="79.5" width="37" height="37" rx="11.1"/><rect x="202" y="82" width="32" height="32" rx="9.6"/>
<rect x="17" y="137" width="42" height="42" rx="12.6"/><rect x="79.5" y="139.5" width="37" height="37" rx="11.1"/>
<rect x="142" y="142" width="32" height="32" rx="9.6"/><rect x="19.5" y="199.5" width="37" height="37" rx="11.1"/>
<rect x="82" y="202" width="32" height="32" rx="9.6"/></g></svg>'''


def masthead(version, url):
    links = ''.join(f'<a href="#{anchor}">{short}</a>' for anchor, short, _, _ in CHAPTERS)
    return f'''<header>
<a class="brand" href="#top">{BRAND}使用指南</a>
<button class="menu" aria-expanded="false" aria-controls="chapters" hidden>目录</button>
<nav id="chapters" aria-label="使用指南目录">{links}</nav>
<a href="#download">下载<i class="icon download"></i></a>
</header>
<main>
<section class="hero" aria-label="GridStruct 使用指南">
<canvas class="waves" aria-hidden="true"></canvas>
<div class="intro">
<div><h1>GridStruct</h1><span class="version">v{version}</span></div>
<div id="download">
<p>在 Windows 上截图、贴图、录屏。从图片和 PDF 提取文字与表格，对照原件逐格核对，再导出到 Excel。识别与翻译都在本机完成。</p>
<a href="{url}" class="primary" download>下载 Windows 便携包（v{version}）<i class="icon download"></i></a>
<details class="resume"><summary>公司网络下载中断？使用断点续传命令</summary>
<div class="command"><code id="resume-cmd">curl.exe -C - -L -O {url}</code>
<button id="copy-resume" type="button" aria-live="polite">复制命令</button></div>
<p>在同一目录打开 PowerShell 运行。中断后重跑同一句即可接着下，不会重头下载。</p></details>
<a href="{POLICY}">代码签名、隐私与卸载政策 <i class="icon arrow-up-right"></i></a></div></div>
<nav class="directory" aria-label="按场景阅读">
<a href="#capture">极速层<span>截图、贴图与划词</span></a>
<a href="#workbench">专业工作台<span>PDF、核验与导出</span></a>
<a href="#start">上手与速查<span>三入口、设置与快捷键</span></a>
</nav></section>'''


def tagged(scope, action, text):
    return f'<span data-scope="{scope}" data-action="{action}">{escape(text)}</span>'


def sheet(scope, rows):
    body = ''.join(f'<tr data-scope="{scope}" data-action="{action}"><th scope="row">{label}</th><td>{text}</td></tr>\n'
                   for action, label, text in rows)
    return f'<div class="sheet"><table><tbody>{body}</tbody></table></div>'


def start():
    entries = sheet("entry", (
        ("tray", "<code>GridStruct-V2.exe</code>", "平时截图用它。只常驻一个系统托盘图标，单击截图，右键打开菜单。"),
        ("document", "<code>GridStruct-Doc.exe</code>", "只处理文件用它。双击看上传页和最近文件，也能把文件拖到程序上，或运行 <code>GridStruct-Doc.exe &quot;A.pdf&quot; &quot;B.tiff&quot;</code>。可与托盘版并用，不多开托盘，窗口全关即退出。"),
        ("updater", "<code>GridStruct-Updater.exe</code>", "由应用调用，负责更新和重启，不是工作界面。"),
    ))
    menu = ' ｜ '.join(' → '.join(tagged('tray', action, label) for action, label in group) for group in TRAY)
    return f'''<p>把 ZIP <strong>完整解压到可写目录</strong>，不要只拿出一个 EXE。截图和文档两个入口共用 <code>_internal</code> 与用户数据。</p>
{entries}
<h3>托盘右键菜单</h3><p>{menu}</p>
<p>注册过的快捷键显示在菜单旁。隐藏后菜单改为「显示全部贴图」。长截图从截图选区进入，托盘里没有独立入口。</p>
<h3>数据迁移与恢复</h3>
<details class="fold"><summary>换电脑或升级前，先备份什么？</summary>
<p>从「设置 → 关于」打开数据目录，退出应用后备份 <code>user-data/</code>。设置在 <code>settings.ini</code>；首次没有配置文件时读取旧版设置，保留有效热键与主动清空的项，缺失或损坏时只补未占用的默认键。</p>
<p>最近文件保留 5 条去重路径，可清空。<code>pins/</code> 存贴图 PNG、<code>session.json</code> 和可能的损坏会话备份；另有翻译包、<code>logs/</code>、<code>update.log</code> 等。里面可能有原图、文字和路径，不要整包外发。另存的图片、录制与导出文件请单独备份。</p>
<p>从 v0.3.3–v0.5.1 可在应用内更新到 v0.5.2。v0.3.2 或更早版本请下载整包。旧文档入口若叫 <code>GridStruct-V2 识别文档.exe</code>，先关闭开机自启并退出，解压到<strong>新目录</strong>，按需移入备份的 <code>user-data</code>，重建快捷方式并重设自启。</p></details>
<details class="fold"><summary>更新中断，主程序打不开怎么办？</summary>
<p>关掉两个入口，在原便携目录运行 <code>.\\GridStruct-Updater.exe --recover .</code> 离线恢复。</p></details>
<details class="fold"><summary>移动目录后，任务栏固定图标怎么修？</summary>
<p>Windows 便携版的两个入口共用应用标识。首次启动、路径或用户变化、上次修复未完成或标记不可读时，检查当前用户固定的同标识快捷方式。失效目标按原 EXE 名原地修复，两个入口互不改写；仍有效的旧路径不强迁，只按需修图标。</p>
<p>检查成功后记录安装路径和 APPDATA。日常启动仍读 <code>user-data/taskbar-shortcuts</code>，匹配才跳过目录扫描和 COM 修复。其他原因造成的白图标可手动取消固定后重新固定。</p></details>'''


def capture():
    tools = sheet("tool-group", (
        (group, f'<kbd>{number}</kbd> ' + '、'.join(tagged('tool', key, name) for key, name in members), detail)
        for number, (group, members, detail) in enumerate(TOOLS, 1)
    ))
    return f'''<p>按 <kbd>Alt+1</kbd> 冻结桌面。悬停找窗口、控件或单元格，单击落框，拖动自由框选或沿格扩选。想直接复制？双击框内确认。要取消，按 <kbd>Esc</kbd>。</p>
{stage('capture')}
<h3>选到正确的一层</h3>
<p>没落框也没拖动时，滚轮向上选外层、向下选内层，换元素后重置。可在设置里改成只吸附窗口。网格连通时可以包住合并格；两行扫描表还要求上下共边、列对齐、每格宽高至少 24 像素等条件。</p>
<p>跨检测块拖选会核对原边缘和邻格，无法确认是同一张表时，从首格自由延伸到松手处，不硬拼旁表。按住 <kbd>Alt</kbd> 脱离网格，按住 <kbd>Shift</kbd> 自由框选或拖边锁定 1:1。</p>
<h3>微调与去空边<small><kbd>Shift+WASD</kbd> 内收选框</small></h3>
<ul><li>框内拖动平移，抓角或边改大小。即使只画四个角点，边中间也能抓。点尺寸提示，输入物理像素宽高，可锁比例，按 Enter 确认。</li>
<li><strong>双击边框去空边</strong>：按多数底色裁切，留 6 个物理像素，可用 Ctrl+Z 撤回。边色不明显或全空时不裁。</li>
<li><kbd>WASD</kbd> 对应上、左、下、右。没框时移光标，有框时和方向键一样移框。Shift 配任一组让对应边内收；Alt 配 WASD 或 Ctrl 配方向键让对应边外扩。如 Shift+W 下移上边，Alt+W 上移上边。</li>
<li>单屏按实际裁剪像素微调，跨屏没有统一原生框时按逻辑单位，最小 4×4 逻辑尺寸。拖动中不微调。Ctrl+A 先选鼠标所在屏，再按选全桌面。</li>
<li>放大镜可看像素与坐标。单独按放 Shift 在 RGB、Hex、HSV、HSL 间切换；按 C 复制颜色并结束。</li></ul>
<h3>复用区域、回看画面与扫二维码</h3>
<p>没落框时，<kbd>R</kbd> 沿用上次确认的区域，拔掉原屏后尽量移回可见屏。<kbd>,</kbd> 回看、<kbd>.</kbd> 前进。含当前帧最多 10 帧冻结桌面与坐标，仅存本进程内存，屏幕变化会清空。取消框选、直接录屏或长截图不记入。历史帧不吸附当前桌面，也不能开始长截图。</p>
<p>选区停稳约 100 毫秒后异步离线解码，换选区会丢弃旧结果。悬停二维码预览看全文，点击有效 HTTP(S) 网址才打开浏览器，点其他内容则复制，两种操作都会结束截图。</p>
<h3>标注工具<small>按数字进组，再按轮换</small></h3>
<p>点小箭头展开组内工具；进组沿用上次选择。输入文字时不抢字母和数字。拖动左柄移动工具条，双击复位。窄屏下长截图、工作台、贴图或保存可能在「更多操作」里。</p>
{tools}
<p>可按工具调预设或自定义颜色、粗细和透明度。启用滚轮调大小后，可调笔宽、字号、序号、马赛克笔刷或强度；支持时 Ctrl+滚轮调颜色透明度。选中后拖移或调柄。连续绘制时 Ctrl 辅助选已有对象（隐私工具除外），Alt 绕过命中。</p>
<h3>分享前，检查遮挡范围</h3>
<p>第 4 组的效果是模糊、像素马赛克、纯色遮盖（不可还原），不是三种识别算法。模糊和像素化不能保证保密，敏感内容请用纯色并逐处检查。</p>
<p>智能脱敏在原始 OCR 结果中查邮箱、至少 8 位的长数字（允许部分分隔符）、货币金额及两位小数等。同类打码则先框一个样本，找匹配文字，不会自动理解所有同类实体。表格同格多行合并判断、逐行遮挡，也检查跨列切片和表外文字，不读人工复核稿。</p>
<p>点遮罩可单独取消，识别过程中切工具可取消任务，完成前限制输出。Ctrl+A 全选标注，Delete 或 Backspace 删除；Ctrl+Z 撤销，Ctrl+Y 或 Ctrl+Shift+Z 重做。</p>
<h3>复制、保存还是继续处理？</h3>
<p><kbd>Enter</kbd> 或 <kbd>Ctrl+C</kbd> 通常复制截图并结束；原图有 OCR 选字时，Ctrl+C 只复制选字并留下，复制按钮或 Enter 复制选字后结束。输入文字标注时按 Ctrl+Enter 确认整图。Ctrl+S 保存 PNG 或 JPG 后可继续，检测到纯色遮盖时限 PNG。</p>
<p><kbd>O</kbd> 打开快捷识别，<kbd>T</kbd> 交给工作台，<kbd>P</kbd> 贴图。后两者结束截图并尽量复用相符的识别结果。Esc 先收起词典或译文弹层，再退出。退出确认默认关；开启后，有未保存标注或改过的识别文字才询问，包含托盘退出、改长截图或录制。</p>
<h3>长截图：先对齐，再补尾</h3>
<p>选区上按 <kbd>L</kbd>，默认手动向下滚，可先切横向向右滚。已有拼接增量、自动滚动或恢复中不能随意换方向。切自动后，控制条用 Space 开始、暂停或继续；Enter 完成后继续标注，Esc 取消。拼图上限 29,000 像素。</p>
<p>固定栏和悬浮遮挡靠重叠区实际露出的像素修补。自动滚动遇鼠标移出区域或窗口变化会暂停，无响应可转手动。画面稳定但失去衔接时，符合条件会反向微滚最多两次；重复内容无法唯一对齐就停拼。</p>
<p>正常往回滚能裁尾。若已失配，会保住确认过的内容，慢慢回滚或拖滚动条回已采集位置再接。纵向暂停或疑似到底，视口正好在拼图末尾、屏下有余量且布局稳定无歧义时，可下拖底边补截；原框变化则保留旧图。补完按 Enter 完成，或 Space 撤销补尾再滚。</p>
<h3>录制区域<small><kbd>Alt+4</kbd> 无声 MP4 或 GIF</small></h3>
<p>按 <kbd>Alt+4</kbd> 或从托盘框选至少 48×48 像素的区域，也可录制全屏。多屏可逐屏快选或跨屏框选，没有单独的双屏合并菜单。截图有选区时可按 <kbd>Shift+R</kbd> 录制屏幕对应位置，不是录标注图。</p>
<p>光标默认显示并记忆选择。倒计时 3 秒，「全屏」可重新选屏；Enter 立即开始或停止，Space 暂停或继续，Esc 取消。录制为无声 H.264 MP4，15 帧/秒。循环预览时可按需转 GIF。Ctrl+C 复制文件，Ctrl+S 保存，Esc 关闭。复制的临时文件只保留到下次录制或退出。</p>'''


def desktop():
    return f'''<p>截图时按 <kbd>P</kbd> 贴出当前图，尽量保留同图的 OCR 校正。按 <kbd>Alt+2</kbd> 或选「贴出剪贴板内容」，优先取图片，其次是非空纯文字。</p>
{stage('desktop')}
<h3>移动、缩放与收起贴图</h3>
<ul><li>默认置顶。拖空白移动，贴近工作区或邻图边缘自动吸附，按 Alt 拖临时绕过。方向键每次挪 1 个逻辑像素。</li>
<li>未锁定时滚轮围绕光标缩放，每档约 1.1 倍或其倒数，范围 20%–500%。Ctrl+滚轮每档调 5 个百分点的不透明度，范围 10%–100%。中键把大小和不透明度都恢复到 100%，再按恢复原值。</li>
<li><kbd>T</kbd> 切置顶，<kbd>L</kbd> 锁定。锁定限制移动、滚轮、旋转和折叠，不是鼠标穿透。穿透时实际不透明度不超过 50%，从托盘「取消所有贴图鼠标穿透」找回操作。</li>
<li>图片按 1 左转、2 右转 90°。Ctrl++ 或 Ctrl+= 放大，Ctrl+- 缩小。Ctrl+0 恢复大小和方向，不改透明度。Space 标注，确认替换并复制，取消恢复。</li>
<li>Shift+双击切换缩略图（视口最多 176×112），Shift+滚轮平移，Ctrl+滚轮仍调透明度。先展开再旋转、标注或缩放。</li>
<li>Ctrl+S 保存。图片可选 PNG、JPG、BMP，按当前方向保存，不带视图缩放与边框。文字贴图可右键编辑、Ctrl+A 全选、Ctrl+C 复制选字、Esc 完成编辑，保存为 .txt。</li>
<li>Esc 有选格先清除，否则关闭。通常会提醒关闭后下次不再恢复；未锁定时双击图片空白直接关，双击识别文字则复制整行。</li></ul>
<h3>选字、选格与求和</h3>
<p>图片默认后台识字，有版式就复用，否则至少两条识别结果才后台找表。格内滑动选字，可跨行；拖过格界改为选格。Shift 拖矩形或按锚点扩选，Ctrl 单击增减同表格子，切表重选。</p>
<p>Ctrl+C 优先复制选格，再是选字、图片。选格去折行，保留非连续空位和合并锚点。右键也能「清洗为 Excel 数字并复制」，不改原图。</p>
<p>贴图和工作台按选格统计，先看整列和单格导出类型，排除文本、编号、超长和歧义项；空白不计入排除数。至少两个可计算数才显示计数、求和、均值。数字混百分数只计数。点求和可复制。</p>
<details class="fold"><summary>右键识别、二维码与多图排列</summary>
<p>右键可按内容复制图片、全部文字、选字、选格或保存。展开的图片可折叠、标注、旋转、缩放；识别中可取消，无结果点「文字识别」，有结果可「打开识别工作台」或确认后重新识别。<strong>「表格识别」直接进表格档</strong>。缩略图先展开才能用完整菜单。</p>
<p>点在识别文字上的菜单另有复制这一行、复制选中文字、工作台和表格识别。图片贴出就独立扫二维码，不必先识字。浮标跟随图中位置，缩略或穿透时收起。网址左击打开、右击复制，普通码点击复制；菜单也可复制码内容或打开有效网址。</p>
<p>常规菜单还能调置顶、锁定、穿透、不透明度（每档 10 个百分点）和关闭。至少两张可见且未最小化时，「全部贴图」可整齐排列或隐藏。按重叠最多的屏幕分组，按位置排网格，尽量不放大。托盘或自定义热键可显隐，隐藏后新开的不在原批次里。</p></details>
<h3>快捷识别卡<small><kbd>O</kbd> 就地核对</small></h3>
<p>截图按 <kbd>O</kbd>，可先在副本去章，不动原图。排队、加载、识别中均可取消，失败、超时或取消后可重试。「无文字」与失败不同。卡片随内容增高，超过约 8 行内部滚动，出结果后可拉边角改大小。收起不删除，再按 O 展开。工作台、复制全文会结束截图。</p>
<p>原图可滑选、双击复制整行或右键复制选字和本行。「文档版式」只在有页面结构时出现，只读；「智能分段」「原样换行」「合并为一行」能编辑。改排版前会保护已有编辑。文字可联动原图，修改截图后可能需要重识。</p>
<p>置信度低于 0.8 且能定位的文字有波浪线，<kbd>F8</kbd> 找下一处。版式里的「合计不符 N（仅核本图）」只统计本图待核差额，悬停看表、行、列，不是循环定位按钮。</p>
<p>版式每张表可单独复制。复制全文时，仅一个表块按专用表格格式复制；混排按阅读顺序拼接，其他排版是纯文字。统计按选中文字或正文中的可识别字段，普通文字不能可靠推断编号列。版式按同表选格或唯一的整表统计，不跨多表猜合计。</p>
<h3>悬停查词，展开参考译文</h3>
<p>在识别编辑区或图片贴图文字上停约 350 毫秒，可查本地英汉词典、看音标和词形、复制释义，也能查 EBITDA、YoY、CAGR 等财税词和 K/M/B、千、万、亿、万亿、bps 换算。美元和元只换量级，不查实时汇率。工作台按整格匹配财税提示。</p>
<p>点「翻译」流式显示参考译文。普通排版选文优先，否则翻全文；版式按整页快照翻译，可复制译表。极矮屏切「查看原文 / 查看译文」。可自动判断方向或指定英中、中英，取消、收起、重译或打开设置。复制前看清是否译完。</p>
<h3>在其他应用里划词<small><kbd>Alt+T</kbd> 划词翻译</small></h3>
<p>运行 Windows 托盘版，在其他应用选中文字按 <kbd>Alt+T</kbd>，或从托盘点「划词翻译」。未截断时先查词，无翻译包也可用词典。可复制释义或数值、整句翻译、返回词典。未命中则流式翻译，缺包点「前往安装」。限 3000 字，截断会提示。</p>
<p>可拖动卡片、选方向、停止或复制译文。复查数字、日期、金额符号和编号差异。Ctrl+C 优先选字，否则复制当前内容，Esc 关闭。</p>
<p>「设置 → 离线翻译」有两个默认关闭的开关：</p>
<ul><li>「选中文字后显示翻译图标」：观察拖选、双击或三击，核实选区和松手位置后显示不抢焦点的 28×28 圆标，点击才开卡。权限、焦点不符时可能不显示。</li>
<li>「兼容更多应用的取词模式」：先用 UIA 直接读取。失败且检查通过时，主动热键或点圆标后可能临时复制再恢复；只探测、不点击不会复制，托盘菜单也不走复制。系统历史可能留痕，有新内容会避免覆盖，恢复失败会询问。</li></ul>
<details class="fold"><summary>哪些应用会跳过读取或兼容复制？</summary>
<p>不读密码控件或提升权限的目标。Teams、Zoom 相关进程 <code>ms-teams teams zoom cpthost zwebview2agent zcefagent</code> 及 <code>gridstruct*</code> 连直接读取也跳过，并非屏蔽所有 WebView2。</p>
<p>以下终端、IDE 和密码管理器额外禁用兼容复制，不等于一律禁止直接 UIA 读取：</p>
<p><code>windowsterminal windowsterminalpreview openconsole cmd powershell powershell_ise pwsh conhost mintty wezterm wezterm-gui alacritty kitty wt hyper tabby conemu conemu64 code cursor pycharm pycharm64 idea idea64 devenv sublime_text rider64 webstorm64 1password bitwarden keepass keepassxc</code></p>
<p>空进程名及以 <code>code - </code>、<code>cursor - </code>、<code>1password</code> 开头的名称也不走兼容复制。</p></details>'''


def workbench():
    findings = sheet("finding", (
        ("LOW_CONFIDENCE", "识别把握低", "加权置信度低于 0.85，或最低值低于 0.70。"),
        ("SPLIT", "跨列拆分", "原文跨列，被自动拆开。对照相邻格核对。"),
        ("COLUMN_PATTERN", "同列编号异常", "同列有足够多的 10 位及以上数字且长度稳定时，检查长编号字符和位数。"),
        ("INK_CONFLICT", "墨迹冲突", "检查长号下方的额外墨迹、斜杠与数字等疑义，不是去黑章。"),
        ("TOTAL_MISMATCH", '<mark class="error">合计不符</mark>', "算出的明细合计和原表不同。"),
        ("INCOMPLETE", "无法完整验算", "合计或明细空缺、有歧义，无法算全。"),
    ))
    return f'''<p>从托盘「识别文档…」、文档程序、截图 <kbd>T</kbd>、识别卡「工作台」或贴图「打开识别工作台」进入。通常先看文档；贴图「表格识别」直接进表格。没有原图的记录不能切换到表格。</p>
{stage('workbench')}
<h3>打开文件与排布三栏<small><kbd>Ctrl+Tab</kbd> 切换文档与表格</small></h3>
<p>上传页选文件、拖入或 Ctrl+V 粘贴，也可从最近打开中选择或清空记录。点文件夹、Ctrl+O 或拖入本地文件：空窗复用，已有内容则另开工作台，不覆盖原窗口。</p>
<p>支持未加密 PDF、PNG、JPG、JPEG、BMP、TIF、TIFF 和 WebP。多文件按文件名自然排序，PDF 逐页、多页 TIFF 逐帧处理，坏文件会说明跳过原因。当前页优先，同图尽量复用已有结果和进行中的任务。</p>
<p>顶栏「文档 | 表格」用 <kbd>Ctrl+Tab</kbd> 切换，点击嵌入表格也能进入该表。<kbd>Ctrl+1</kbd> 原图、<kbd>Ctrl+2</kbd> 结果、<kbd>Ctrl+3</kbd> 译文，分别切换显隐。卡头菜单可左右移栏，记忆栏序和原图折叠状态。折叠结果会停用校对键。齿轮进设置，右键可置顶窗口。</p>
<p><kbd>Alt+←</kbd>、<kbd>Alt+→</kbd> 翻页，或输入页码后按 Enter。<strong>Esc 不直接关窗</strong>，先结束拖动、关闭译文、清选择、取消等待导出或金额预览等；上传页不退出。Ctrl+3 折叠译文会保留任务。关窗请点关闭按钮，先保存需要的结果。</p>
<h3>电子 PDF 与扫描件走不同路径</h3>
<p>电子 PDF 优先读可用文字层和字形坐标，必要区域补识，来源可见「PDF 文字层」「图像识别」或两者结合。扫描页走图像 OCR，纯矢量无文字页不直接当扫描件。</p>
<p>图片和扫描页首次准备时检测倾斜及局部红蓝印章。含原生文字的 PDF 跳过自动处理；传入图片已有编辑草稿也跳过。去章尽量保留红字负数、彩色表头和负号，不能保证找回遮住的字。</p>
<p>原图底栏 Ctrl+Alt+← / → 左右转 90°；Ctrl+Alt+D 估角纠偏，再点还原，不是手输角度。通常检测范围 0.4°–15°；自动处理低于 0.7° 要更强一致性，0.3° 至不足 0.5° 还要改善表格证据。橡皮擦可去红蓝章或还原。</p>
<p><strong>旋转、纠偏或去章会从原图重绘并重新识别。</strong>有草稿、改字、确认、导出类型覆盖或受影响的手动续表等未导出修改会先询问，继续可能清空人工修改。</p>
<p>滚轮围绕指针缩放原图，也可用比例下拉、滑条、加减按钮或 Ctrl++、Ctrl+=、Ctrl+-；Ctrl+0 适合窗口。中键、空白处左拖或 Space+左拖平移。</p>
<h3>框表、调网格与对照原图</h3>
<p>从表格线、文字空白与对齐、SLANet_plus 结构中择优；浅线、断线会结合交点判断，无完整边框时按列缝、点线等归并多行记录。原生 PDF 图形斜杠、闭合扫描表孤格的 / 可从墨迹补回，和斜体 1 难分时保留待核。</p>
<p>按可用证据试「自动网格」「按文字行」「仅留外框」「按表格线」「按对齐列」「按文字坐标」。结果换格或复核跳转会高亮原图，必要时居中；已在中央或正拖图时不反复移动。原图也能反选，合并格看锚点。</p>
<ul><li>焦点放在表格原图上，按 <kbd>R</kbd> 连续画框、移动整框、拖边角。Tab 循环切框，Delete 或右键删除这个框。再点工具或 Esc 结算画好的框，仅撤未松手的预览。</li>
<li><kbd>S</kbd> 选择与拖线；<kbd>H</kbd> 加横线、<kbd>V</kbd> 加竖线、<kbd>D</kbd> 删线，也可以分别按 Shift、Ctrl、Alt 单击。边缘可加线，拖角调界。</li>
<li>方向键选格，Shift+方向键扩选，Ctrl+方向键选内线，再按方向键微调 1 像素，Delete 删线。<kbd>M</kbd> 合并，<kbd>U</kbd> 取消合并。右键按落点提供加线、删线、合并和取消合并。</li></ul>
<p>改网格会用已有文字重新分格，保留调框前复核历史和失败回滚快照。表格用 Ctrl+Z 撤销、Ctrl+Y 重做。</p>
<h3>六类核验提示（Finding）<small><kbd>F8</kbd> 下一处</small></h3>
<p>一格可能有多个原因，状态分待核、已改、已确认。<mark class="warning">黄色待核</mark>，红色提示合计不符。</p>
{findings}
<p><kbd>F8</kbd>「下一处」先提交编辑，在<strong>当前表</strong>按顺序循环全部待核格，包括无法完整验算的格子，不替你确认。文档档 F8 只循环本页低置信或待核来源块。</p>
<p><kbd>Ctrl+Enter</kbd>「确认并下一处」提交当前格，内容没变才尝试确认。刚改完仍不平，不会自动认可新差额。本表清完后按已识别表顺序跨表、跨页，从末页可绕回。未完成和失败页另报。明细和合计证据都不变才沿用确认。</p>
<p>只看错合计？表格档点「合计不符 N · F8」只循环本表待核错合计；键盘 F8 仍跑全部待核。文档档点嵌表提示或表本体，会切入该表，先定位第一处错合计。</p>
<h3>编辑、填充、清洗金额与冻结</h3>
<ul><li>结果格可直接编辑。方向键、Tab 或 Shift+Tab 换格，Enter 提交并前进，Alt+Enter 格内换行。Delete 或 Backspace 只清内容。</li>
<li>Ctrl+C 复制选格。Ctrl+V 从当前格粘贴矩形 TSV，行列不齐、越界、起点在合并覆盖格或多格跨合并会拒绝。Ctrl+D 逐列用选区首格向下填，合并覆盖格按锚点去重。</li>
<li>右键可选「清洗选区为 Excel 可计算数值」、多行向下填充、自动或强制按数值 / 文本导出，以及合并或拆分单元格。清洗会直接改格，可撤销，跳过文本、编号及歧义项。</li>
<li>工具区「统一金额」先预览再应用，Esc 取消，歧义保留。旁边箭头另有「清洗为 Excel 数值」。右键行列头可删除行列，至少留一行一列。列头可设整列导出类型，双击边线适宽。</li>
<li>左上分界柄向下或向右拖冻结行列，拖回顶部或左侧取消。窗口限制可见冻结量，Excel 同步合法冻结边界。选格看底部统计，悬停看异常、改前值、显式导出类型与整格财税提示。</li></ul>
<h3>跨页续表、冲突和失败页</h3>
<p>在页内表标签或「切换工作表」选表。本页首表可「接上一页」末表，自动接续后可断开。按组首表对齐，重复表头去重。无表头时也可能接续，但要同宽、前表有足够表头证据，并有连续线索或数值列吻合。</p>
<p>上页以总计或合计结束、出现不同新标题、单位或币种冲突时不自动接。单位、币种行本身不算新标题。部分缺列但能唯一配对时可对齐；新增列、重名或缺表头导致配对不唯一时分表，不按位置硬拼。冲突条能定位本页与前面相关页或列，也能关闭。</p>
<p>点击失败页码，再点「重试此页」，不覆盖其他页人工改字。导出可选「导出全部（等待识别完成）」或「导出已完成部分（N 页）」。等待可取消，跳过失败页前会列出页码请你确认。</p>
<p>部分导出的默认文件名带「部分（已完成N页，共M页）」。单框还在重算也不算完整页，不跨缺页续表。完成提示区分未检测到表的页，无可导出内容会提醒。</p>
<h3>文档、译文与导出</h3>
<p>文档保留版式，文字块可编辑，嵌表切到表格档改。纯文字可调排版，「去空格」只影响复制。草稿不能自动分块时保留全文；符合条件时可「改用文档版式」或「纳入校对表格」，替换前会先确认。</p>
<p>文档档 Ctrl+Shift+C 复制当前页，有表时另带 HTML；也能复制 Markdown，复杂表格依赖接收端支持。Ctrl+S 导出当前文字 .txt；「导出 Word」另存 .docx，原文可选多页范围，重叠或待确认表未纳入会提示。译文 Word 仅限当前已更新完成页。</p>
<p>先结束格子编辑，再展开只读参考译文，原图、结果、译文可并排。按段或格流式翻译，复用会话缓存，不改原文。可切方向、取消、重试或重新翻译（绕过缓存），留意数字、日期、金额符号和编号差异提示。</p>
<p>可复制译文或整张译表；选多列、跨合并格时，右键「复制选中译文」或按 Ctrl+C，按原文列类型和单格覆盖取锚点，保留空位、合并与换行。</p>'''


def excel():
    return f'''<p>在表格档，Ctrl+Shift+C 复制当前整表和已接续部分，Ctrl+S 打开导出。可选 <mark class="excel">Excel 工作簿 .xlsx</mark>、附带溯源批注的工作簿或网页 .html；单表还能导出 .csv。通常一表一个工作表，续表按组。</p>
{stage('excel')}
<h3>哪些数能算，哪些必须逐位保留？</h3>
<p>先看完整列标题和样本，再应用单格显式覆盖。编号、日期等文本列按文本保护。未明确为数值时，<strong>≥12 位整数保留为文本</strong>。明确数值列或强制按数值时，安全的 12–15 位整数仍可写成真数值。</p>
<p><strong>超过 15 个数字字符</strong>（不计符号和小数点）、有前导零或分隔异常，即使强制按数值也回退文本。无币种的 1,234 这类单组三位尾数可能有歧义，保留原文。</p>
<p>明确的负号和会计括号按负数处理。可保留千分位、小数位、币种和百分比显示，百分比数值除以 100。</p>
<h3>复制到 Excel 与导出 CSV 有什么区别？</h3>
<p>表格复制同时写入 TSV 和 Excel HTML。TSV 保留原值，疑似公式文本前加单引号；HTML 附带文本类型或数值与格式。CSV 也防公式，但没有列类型。普通选字、只收 TSV 的应用或直接打开 CSV，仍可能把长号转成科学计数。要逐位保留，优先用 XLSX。</p>
<p>公式风险包括以 <code>= @ {{= ＝ ＠</code> 开头及不属于正常带符号数字的 <code>+ -</code> 等，不会把正常负数当公式。XLSX 禁止字符串自动变成公式、网址或数字，按判定写文字或数值，支持合并、行列宽高和冻结。网页导出不同于 Excel 专用剪贴板。</p>
<h3>已确认但仍不平，导出后还能看见吗？</h3>
<p>能。默认工作簿保留仍待核的提示和已确认但原凭证仍不平的 <code>TOTAL_MISMATCH</code>。普通待核为黄底，<mark class="error">合计不符</mark>用红底和批注说明。不会把所有已改或已确认记录都写进批注。</p>
<p>选择「附带溯源批注」会另写来源页码、修改前后的文字，不嵌原图、截图链接或坐标。</p>'''


def settings():
    groups = sheet("settings", (
        ("general", "常规", "外观默认跟随系统，可选浅色或深色。开机自启看 Windows 当前用户实际设置，在托盘版更改。"),
        ("capture", "截图", "只识别整个窗口、显示十字辅助线、退出截图前确认默认关。标注工具共用颜色默认开，荧光笔独立。"),
        ("save", "保存", "输入或浏览保存目录，留空用图片文件夹。默认 PNG，也可选 JPG。"),
        ("ocr", "文字识别", "识别后直接复制文字默认关，贴图后自动识别默认开。后台贴图识别不会因此覆盖剪贴板。"),
        ("keys", "快捷键", "改六项全局热键、恢复默认。展开「窗口内快捷键速查」看场景键，不能在这里改绑窗口键。"),
        ("translation", "离线翻译", "选中文字后显示翻译图标、兼容取词、启动后自动准备离线翻译均默认关，需托盘版。可看包状态、存储和许可，下载、取消或继续下载、导入本地 ZIP、清除未完成下载、释放内存或卸载翻译包。"),
        ("about", "关于", "复制版本号、检查更新、展开高级更新设置改源或恢复默认、看使用说明、打开数据目录、反馈问题。页脚有作者站、GitHub 项目、开源许可和第三方许可。"),
    ))
    layers = sheet("layer", (
        ("app", "<code>app</code>", "应用程序和界面资源"),
        ("models", "<code>models</code>", "两个 PP-OCRv6 small ONNX 识别模型和 slanet-plus 表格模型"),
        ("runtime", "<code>runtime</code>", "两个入口共享的运行库"),
    ))
    sources = sheet("update", (
        ("default", "新安装默认 / 恢复默认", f"<code>{BASE_URL}/manifest.json</code>"),
        ("cleared", "清空地址后尝试", f"<code>{PROJECT}/releases/latest/download/manifest.json</code>"),
    ))
    return f'''<p>从托盘或工作台齿轮打开设置，<kbd>Ctrl+F</kbd> 搜索，Esc 关闭。逐项即改即存，没有统一保存按钮。目录和源地址在结束编辑或关窗时提交。失败只回滚本次更改，热键或自启恢复失败会提醒。部分系统操作要从托盘打开。</p>
<details class="fold"><summary>七组设置与初始值</summary>{groups}<p>默认值只在没有保存该项时使用，不覆盖旧配置。</p></details>
<h3>安装中英离线翻译包</h3>
<p>便携主包不带翻译模型。在 64 位 Windows 的「设置 → 离线翻译」下载约 1 GB 的 Hy-MT3-1.8B，或用「导入本地 ZIP」完全离线安装。两种方式都校验固定大小、摘要、清单及文件，不能导入任意模型。</p>
<p>下载优先找当前更新清单的匹配包。清空源且无环境覆盖、主源缺包或符合换站条件时，备用为 GitHub 单独的 <code>translation-pack-v2</code> 发布。默认镜像元信息不符可退回内置地址，自定义清单不符则报错。支持分块重试、取消及通过校验后的断点续传，不保证跨站续传。</p>
<p>同一登录会话、目录和包版本下，两个入口共享本地后台服务，通过 <code>127.0.0.1</code> 推理。默认按需加载，可开启启动预热。空闲 5 分钟自动释放模型内存，最后一个客户端断开后回收服务。手动释放会中断翻译但不卸载；卸载不删你另存的 ZIP。</p>
<details class="fold"><summary>核对离线包文件与许可</summary>
<p>包名 <code>hy-mt3-1.8b-i1-q3_k_m-llama-b12927-win-x64-v2.zip</code>，含 i1-Q3_K_M GGUF、llama.cpp b12927 的 llama-server.exe 和运行库。安装到 <code>user-data/translation/</code> 下的包 ID 目录。第三方模型和运行库按随包许可使用，不套用项目的 MIT 许可。</p></details>
<h3>增量更新：只下载变化的层</h3>
<p>托盘「检查更新」或「设置 → 关于 → 检查更新」，核对版本、说明、变化层和大小。点「下载并更新」，校验后选「立即重启更新」，过程中可取消。请先导出工作并关闭另一入口。重启前会检查未保存截图，提醒本进程工作台将关闭。托盘版会先保存贴图，保存失败不交接。</p>
{layers}
<p>按已安装内容摘要比较，下载变化层的完整 ZIP，不是二进制差分。校验大小、SHA-256 和层内文件归属，拒绝降版和同版覆盖。事务备份支持失败恢复。不替换 <code>user-data/</code>，翻译包也不是第四层；更新诊断仍可能写入 <code>user-data/update.log</code>。</p>
<h3>默认源、清空源与 GitHub 的区别</h3>
{sources}
<p>可填自有 HTTPS 清单。环境变量 <code>GRIDSTRUCT_UPDATE_URL</code> 可覆盖默认或清空后的地址；明确保存的非空地址直接使用。只有网络不可达、HTTP 服务不可用等情况才尝试切站，下载中还需复核同版同层同文件计划。证书、违规重定向、摘要或内容不符时请停止并核对来源。</p>
<p><strong>v0.5.2 的 GitHub Release 仅含便携整包，不含增量清单或三层 ZIP。</strong>清空地址或默认源失联后，不能保证从 GitHub 增量更新，也不会自动改下整包。请恢复默认源，或手动下载完整 ZIP。翻译包是另一条独立发布。</p>'''


def shortcuts():
    buttons = ['<button value="" aria-pressed="true">全部</button>']
    rows = []
    for scope, (title, bindings) in SHORTCUTS.items():
        buttons.append(f'<button value="{scope}" aria-pressed="false">{title}</button>')
        for action, binding, label in bindings:
            keys = ' / '.join(f'<kbd>{escape(key)}</kbd>' for key in binding.split(' / ')) if binding else '未设置'
            rows.append(f'<tr data-scope="{scope}" data-action="{action}"><th scope="row">{title}</th>'
                        f'<td>{keys}</td><td>{escape(label)}</td></tr>')
    return f'''<p>只有「全局」组在其他应用也生效。下表是初始值，识别文档和显隐全部贴图默认未设置，没有全局长截图键。</p>
<p>从托盘「设置 → 快捷键」点输入框按新组合。只收一组；字母和数字须配 Ctrl、Alt 或 Win，可叠加 Shift。也支持 F1–F24 和 PrintScreen。Esc 取消录入，除截图外可清除，也能恢复默认。重复或被占用会提示，注册失败回滚。</p>
<div class="filters" role="group" aria-label="筛选快捷键">{''.join(buttons)}
<input type="search" aria-label="搜索按键或动作" placeholder="搜索按键或动作"></div>
<div class="sheet keys"><table aria-label="默认快捷键"><tbody>{''.join(rows)}</tbody></table></div>
<p id="empty" role="status" hidden>没有匹配的快捷键，请换个关键词或选择「全部」。</p>'''


def privacy():
    return '''<p>截图、文档、文字识别、校对和翻译内容都在本机处理，应用不上传。截图与贴图中的二维码均在本机离线解码，只有主动点击有效 HTTP(S) 网址才交给系统默认浏览器打开。</p>
<h3>哪些操作会联网？</h3>
<p>主动检查或下载更新、下载可选包、打开使用说明、作者站、项目、许可、二维码链接或使用 Teams 反馈时会联网，外站可能收到 IP 和访问路径。请保管贴图会话、诊断、剪贴板历史和导出文件，脱敏和译文都要人工复核。</p>
<h3>签名状态</h3>
<p>计划接入 SignPath Foundation，当前尚未由该服务签名。计划范围仅限由可信公开 Actions 从源码构建的三个自有 EXE，不包括第三方 DLL、可选翻译引擎或外部二进制。SHA-256 校验不等于签名认证。</p>
<h3>反馈前，先检查模板</h3>
<p>「设置 → 关于」里的 <a href="https://clayclay.cc/">Clay Bai</a> 打开作者网站，不是 Teams。配置了有效收件人时点「反馈问题」，会将收件人和预填消息交给 <code>teams.microsoftonline.cn</code> 启动页，同时复制模板，必要时 Ctrl+V，检查后自行发送。消息过长先缩短问题类型示例，仍过长或打不开时仅复制并提示。没有收件人时只显示「复制反馈模板」。</p>
<p>请填写问题类型、复现步骤、实际和期望结果。请求反馈时才读取以下四行脱敏摘要，不附用户名、主机名、IP、路径、进程或文档正文：</p>
<ol><li>版本、便携版或源码、应用与任务栏主题、离线翻译安装状态。</li>
<li>Windows 版本与 Build。</li><li>过滤后的 CPU、逻辑线程数及物理总内存。</li>
<li>屏幕数量、主副屏、分辨率和缩放，最多列三屏。读取异常时使用「未知」或通用 CPU 名称。</li></ol>
<h3>四步彻底卸载</h3>
<ol><li>从托盘「设置 → 常规」关闭开机自启，移除当前用户的 PixShot 启动项。</li>
<li>保存工作，关闭独立文档窗口，再从系统托盘右键菜单退出。</li>
<li>需要保留设置、贴图或离线包时，先把 <code>user-data</code> 移到程序目录外。</li>
<li>删除便携程序目录。自行另存的图片、录制和文档请另行处理。</li></ol>'''


CHAPTERS = (
    ("start", "上手", "解压与三个程序入口", start),
    ("capture", "截图", "截图、标注与录屏", capture),
    ("desktop", "贴图与划词", "贴图、快捷识别与划词翻译", desktop),
    ("workbench", "工作台", "专业工作台：PDF 与表格核验", workbench),
    ("excel", "导出", "导出 Excel：数值与安全边界", excel),
    ("settings", "设置", "设置、离线翻译与增量更新", settings),
    ("shortcuts", "快捷键", "快捷键速查", shortcuts),
    ("privacy", "隐私与卸载", "隐私、反馈与卸载", privacy),
)


def render_guide(version, base_url=BASE_URL):
    url = portable_url(version, base_url)
    sections = '\n'.join(f'<section id="{anchor}"><h2>{title}</h2>\n{render()}</section>'
                         for anchor, _, title, render in CHAPTERS)
    script = (ASSETS / "guide.js").read_text(encoding="utf-8")
    waves = (ASSETS / "waves.frag").read_text(encoding="utf-8")
    return f'''<!doctype html>
<html lang="zh-CN" id="top">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light">
<title>GridStruct-V2 v{escape(version)} 使用指南</title>
<style>{stylesheet()}</style>
</head>
<body>
{masthead(escape(version), escape(url))}
<article>{sections}</article>
</main>
<footer class="wrap"><a href="https://clayclay.cc/">clayclay.cc</a><a href="{PROJECT}">GitHub</a><a href="#top">回到顶部 ↑</a></footer>
<script type="x-shader/x-fragment" id="gradient-waves">{waves}</script>
<script>{script}</script>
</body>
</html>
'''


def build_guide(output, version=None, base_url=BASE_URL):
    version = default_version() if version is None else version
    output.write_text(render_guide(version, base_url), encoding="utf-8", newline="\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--version", help="发布版本号，默认读取 settings/dialog.py 的 _VERSION")
    parser.add_argument("--base-url", default=BASE_URL, help="下载地址前缀")
    args = parser.parse_args(argv)
    build_guide(args.output, version=args.version, base_url=args.base_url)


if __name__ == "__main__":
    main()
