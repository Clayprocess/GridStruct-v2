"""生成独立的中文使用说明，发布环境只需 Python 标准库。"""

import argparse
from html import escape
from pathlib import Path
import re
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
BASE_URL = "https://downloads.clayclay.cc/stable"
VERSION_RE = re.compile(r"[0-9]+(?:\.[0-9]+){0,2}")


def default_version():
    text = (ROOT / "settings/dialog.py").read_text(encoding="utf-8")
    match = re.search(r'^_VERSION = "(.+)"', text, re.MULTILINE)
    if not match:
        raise ValueError("无法从 settings/dialog.py 读取 _VERSION")
    return match.group(1)


def portable_url(version, base_url=BASE_URL):
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        raise ValueError(f"无效版本号：{version!r}")
    base = base_url.rstrip("/")
    target = urlsplit(base)
    if (target.scheme != "https" or not target.hostname
            or target.netloc.lower() != target.hostname
            or target.query or target.fragment
            or not re.fullmatch(r"[a-z0-9.-]+", target.hostname)
            or re.search(r"[\x00-\x20\"'<>\\#`&;|$()\x7f]", base)):
        raise ValueError(f"无效下载地址前缀：{base_url!r}")
    return f"{base}/GridStruct-V2-v{version}-portable.zip"


def build_guide(output, version=None, base_url=BASE_URL):
    version = default_version() if version is None else version
    url = portable_url(version, base_url)
    command = f"curl.exe -C - -L -O {url}"
    safe_url = escape(url, quote=True)
    safe_version = escape(version, quote=True)
    safe_command = escape(command, quote=False)
    output.write_text(f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>GridStruct-V2 使用说明</title>
<style>
body {{ max-width: 40rem; margin: auto; padding: 2rem 1.25rem; font: 1rem/1.75 system-ui, sans-serif }}
h1 {{ font-size: 1.65rem }}
h2 {{ font-size: 1.2rem; margin: 2rem 0 .5rem }}
p {{ margin: .5rem 0 }}
kbd {{ font: inherit; border: thin solid; border-radius: .35rem; padding: .1rem .4rem }}
.download-box {{ margin: 1.25rem 0 }}
.download-btn {{ display: inline-block; padding: .55rem 1.1rem; border-radius: .5rem; background: CanvasText; color: Canvas; text-decoration: none; font-weight: 600 }}
.download-btn:hover {{ opacity: .88 }}
.resume-box {{ margin-top: .75rem; font-size: .92rem }}
.resume-box summary {{ cursor: pointer; opacity: .82 }}
.resume-box[open] {{ margin-top: .85rem }}
.cmd-row {{ display: flex; flex-wrap: wrap; align-items: stretch; gap: .5rem; margin-top: .6rem }}
.cmd-row pre {{ flex: 1 1 20rem; margin: 0; padding: .6rem .75rem; border: thin solid; border-color: color-mix(in srgb, currentColor 22%, transparent); border-radius: .45rem; background: color-mix(in srgb, currentColor 5%, transparent); overflow-x: auto; font: .86rem/1.5 ui-monospace, SFMono-Regular, Consolas, monospace }}
.copy-btn {{ padding: .45rem .85rem; border: thin solid; border-color: color-mix(in srgb, currentColor 25%, transparent); border-radius: .45rem; background: transparent; color: inherit; font: inherit; cursor: pointer; white-space: nowrap }}
.copy-btn:hover {{ background: color-mix(in srgb, currentColor 8%, transparent) }}
.resume-note {{ margin-top: .45rem; font-size: .88rem; opacity: .8 }}
</style>
</head>
<body>
<main>
<h1>GridStruct-V2 使用说明</h1>
<p>用于 Windows 截图、标注、贴图、录屏、图片与 PDF 文字识别、表格导出和离线翻译。</p>
<p><a href="https://github.com/Clayprocess/GridStruct-v2/blob/master/docs/CODE_SIGNING_POLICY.md">代码签名与隐私/卸载政策（Code Signing Policy）</a></p>
<section class="download-box" aria-label="下载便携包">
<p><a class="download-btn" href="{safe_url}" download>下载 Windows 便携包（v{safe_version}）</a></p>
<details class="resume-box">
<summary>公司网络下载中断？使用断点续传命令</summary>
<div class="cmd-row">
<pre><code id="resume-cmd">{safe_command}</code></pre>
<button type="button" class="copy-btn" id="copy-resume">复制命令</button>
</div>
<p class="resume-note">在 PowerShell 中运行；中断后重跑同一句即可接着下，不会重头下载。</p>
</details>
</section>
<p>将便携包完整解压到可写目录，运行 GridStruct-V2.exe。右键点击系统托盘图标可打开设置。</p>
<h2>默认快捷键</h2>
<p><kbd>Alt+1</kbd> 框选截图，再选择标注、长截图、识别文字或转表格。马赛克支持「模糊 / 像素 / 纯色」三态图标切换。</p>
<p><kbd>Alt+2</kbd> 将剪贴板里的图片贴在桌面上，方便对照。</p>
<p><kbd>Alt+4</kbd> 选择屏幕区域开始录制。</p>
<p><kbd>Alt+T</kbd> 选中文字后翻译。按键冲突时可在「设置 → 快捷键」中修改。</p>
<h2>识别文档与表格</h2>
<p>从托盘选择「识别文档」，打开图片或 PDF。工作台前台优先让路并跨视图复用缓存结果；自动识别跨页续表，遇新标题、总计行或列冲突时保持分表并在表格卡给出轻量定位提示（伴随的单位/币种行不误作新标题）。</p>
<p>对照原文校正识别结果，按 <kbd>F8</kbd> 跳转待核对项（含无法完整验算的合计），按 <kbd>Ctrl+Enter</kbd> 提交或确认并跨页继续。点击失败页码可跳转到该页，再点击「重试此页」单独重试。导出 Excel 时数值列写入真数值并保留显示格式，长账号和前导零保留为文本。</p>
<p>此功能默认没有快捷键，也可以把文件拖到「GridStruct-Doc.exe」上。</p>
<h2>离线翻译</h2>
<p>在「设置 → 离线翻译」通过自有域名一键下载并安装翻译包（支持分块续传，不可达时回退 GitHub Releases），或从本机导入 ZIP。
安装后，识别与翻译均在本机完成，不上传截图或文档。</p>
<h2>增量更新</h2>
<p>在「设置 → 关于」点击「检查更新」，确认版本和下载大小后下载并重启。
只下载有变化的应用、OCR 模型或运行时，保留个人配置和离线翻译包。</p>
<p>默认使用自有更新源，清空地址或连接失败时使用 GitHub。校验失败时请停止安装并核对来源。</p>
<p>迁移前可从「关于」打开数据目录。退出程序后备份整个 user-data 文件夹。</p>
<p>旧版若使用中文文件名的文档入口，请关闭自启并退出，将完整包解压到新目录，迁移 user-data 后重新设置自启和快捷方式。</p>
<h2>隐私与联网</h2>
<p>截图、文档以及识别与翻译内容全部在本机离线处理，不上传。仅在主动检查或下载更新、下载可选离线翻译包、打开使用说明或反馈等链接时联网。
默认下载源为 downloads.clayclay.cc 或 GitHub，也可自行指定更新源。反馈链接会将收件人和预填模板传给 Microsoft Teams 启动页。</p>
<p>截图与贴图中的二维码均在本机离线解码。仅当用户主动点击二维码中的 HTTP(S) 链接时，程序才会交由系统默认浏览器打开该链接。</p>
<h2>卸载</h2>
<ol>
<li>在「设置 → 常规」关闭开机自启并保存。</li>
<li>保存工作，关闭独立文档窗口，右键点击系统托盘图标退出程序。</li>
<li>要保留设置、历史和翻译包，请先将 user-data 移到程序目录外。无需保留时可一并删除。</li>
<li>删除便携程序目录。</li>
</ol>
</main>
<script>
(function () {{
  var btn = document.getElementById("copy-resume");
  var code = document.getElementById("resume-cmd");
  if (!btn || !code) return;
  var timer = 0;
  function done() {{
    btn.textContent = "已复制";
    clearTimeout(timer);
    timer = setTimeout(function () {{ btn.textContent = "复制命令"; }}, 1800);
  }}
  function fallback(text) {{
    var area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    var ok = document.execCommand("copy");
    document.body.removeChild(area);
    if (ok) done();
  }}
  btn.addEventListener("click", function () {{
    var text = code.textContent || "";
    if (navigator.clipboard && navigator.clipboard.writeText) {{
      navigator.clipboard.writeText(text).then(done, function () {{ fallback(text); }});
    }} else {{
      fallback(text);
    }}
  }});
}})();
</script>
</body>
</html>
""", encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--version", default=None, help="发布版本号，默认读取 settings/dialog.py 的 _VERSION")
    parser.add_argument("--base-url", default=BASE_URL, help="下载地址前缀")
    args = parser.parse_args(argv)
    build_guide(args.output, version=args.version, base_url=args.base_url)


if __name__ == "__main__":
    main()
