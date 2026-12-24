# 参与开发

使用 Windows 和 Python 3.10 或更高版本。日常回归使用 Python 3.12。在仓库根目录打开 PowerShell，创建环境并安装开发依赖。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

## 提交前自检

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m pytest -v -m "not windows_integration"
.\.venv\Scripts\python.exe -X utf8 tools/smoke_check.py
```

pytest 覆盖单实例、架构边界和表格校对。离屏冒烟使用合成图片，涵盖截图、标注、贴图、真实本地 OCR 和明暗渲染。仅检查跨列表格时，也可运行 `python tools/check_table.py --cross-column-only`，它复用 pytest 中的场景。

按改动选择已有专项。修改设置保存时运行 `tools/check_settings_save.py`，修改表格拖线或回退时运行 `tools/check_table_interrupt.py`，修改退出确认时运行 `tools/check_annotation_end.py`。CI 还会运行 OCR 窗口和截图卡片回归。运行可见桌面探测前，在 PowerShell 中执行 `Remove-Item Env:QT_QPA_PLATFORM` 以恢复系统显示平台。

## 提交说明

说明用户可观察的行为、改动原因和实际运行过的验证。窗口改动按项目约定检查明暗渲染；涉及全局热键、跨屏 DPI 或桌面捕获时，写明实机环境和覆盖范围。模块边界、样式与状态归属见[开发约定](AGENTS.md)，Windows 便携包构建和验收范围见[项目说明](README.md)。


## 正式发版的 Defender 门禁

`release.yml` 的独立 `defender-gate` 作业在一次性的 Windows 托管 runner 上
使用构建作业上传的实际便携 ZIP，恢复主动防护、更新病毒库，记录引擎、签名版本及
三个 EXE 的 SHA-256。逐个扫描并检查检测记录、扫描后文件摘要；检测、扫描错误、
防护不可用或显式排除项残留均阻断 GitHub Release 和 R2 发布，不把未完成视为通过。

门禁下载 SHA-256 与 GitHub 公布值一致的上一正式便携版，在临时目录中使用上一版
独立更新器执行真实候选三层包替换、重启及用户数据保留测试。原有离线回滚探针不变。
这里使用本地合成更新站，不以此代替公司 Windows 的网络、云端检测策略或桌面实测。

若检测到异常，根据日志中版本、检测名称及 EXE 摘要定位原始发布/候选样本，交
[Microsoft Security Intelligence](https://www.microsoft.com/en-us/wdsi/filesubmission)
复核；正常通过的版本无需送审。不得通过关闭防护、添加排除项或恢复隔离文件放行。
微软最终判定及更新病毒库后的复测均应记录，不能视为未来版本的永久白名单。
