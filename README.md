# GridStruct-V2

[English](#english) | [中文](#中文) · [项目主页](https://gridstruct.clayclay.cc/) · [Releases](https://github.com/Clayprocess/GridStruct-v2/releases) · [Code signing policy](https://github.com/Clayprocess/GridStruct-v2/blob/master/docs/CODE_SIGNING_POLICY.md)

On-device document extraction, verification, and translation powered by open-source local models — built for data-sensitive finance, audit, and office workflows on Windows.

由开源本地模型驱动的端侧文档提取、核验与翻译——专为重视数据安全的财务、审计与办公工作流打造。

## English

### Why GridStruct-V2

A single amount may need a quick check against a screenshot. A multi-page statement needs a record of which totals disagree and which pages were exported. GridStruct-V2 supports both tasks on the same Windows desktop, keeping the source visible as you review the results.

**On-device open-source models.** PP-OCRv6 small reads scanned text. SLANet-plus supports table structure recognition. The optional HY-MT3 pack translates between Chinese and English. All inference runs locally. The app never uploads documents, screenshots, recognized text or translations. Shared OCR results and table data structures let developers integrate additional local models without rewriting the review and export workflow.

### Two-layer workflow

#### Instant layer

| Task | How it works |
| --- | --- |
| Capture and read | Press `Alt+1`, select a region and press `O` for quick OCR. Copy a line or a table directly from the capture. Mosaic combines Blur, Pixel and Solid icons in one compact menu. |
| Check amounts | `Alt+2` pins clipboard content. After OCR, an image pin detects tables in the background. Select multiple cells to check the sum or copy the range into Excel. |
| Record or translate | `Alt+4` starts region selection for recording. Select text in another app and press `Alt+T` to translate with the optional pack. |
| Read QR codes | Captures and pinned images decode QR codes silently and offline. Opening a link requires a click. |

#### Professional workbench

Press `T` after selecting a region, or open `GridStruct-Doc.exe` for images, multi-page TIFFs and PDFs. Every entry opens the Document tab. Click an embedded table to refine it in the Table tab, or press `Ctrl+Tab` to switch tabs.

Click the folder icon at the top left, press `Ctrl+O` or drop files onto the workbench. If it already contains a document or a capture, the files open in a separate window so edits and recognition can continue.

1. **Extract.** Read usable text directly from digital PDFs and use OCR for scans. On borderless tables, spacing and repeated alignments help recover columns and wrapped entries.
2. **Verify.** Compare cells with the source and correct grid lines. Each `Finding` records an issue such as uncertain text, incomplete detail (totals marked unverifiable) or a total mismatch. Press `F8` to jump to the next item or `Ctrl+Enter` to submit/confirm and continue across pages. Excel exports preserve review flags and notes, including acknowledged discrepancies.
3. **Join pages deliberately.** Continuation tables are detected automatically when headers match (or when a headerless continuation follows a matching layout), stopping at grand totals or new table titles (while treating `单位:` / `币种:` lines as metadata rather than new titles). Conflicting tables stay separate with a lightweight locator banner on the Table tab (jump to the conflicting column or dismiss the notice). Click a failed page number to jump to that page, then click Retry this page.
4. **Export.** Foreground-priority scheduling yields background work to the page you are viewing, and cached results are reused across Document, Table and Translation views. Wait for all pages or explicitly export completed pages. Failed pages require confirmation before skipping. Partial filenames show page counts. Spreadsheet copy and export treat suspected formulas as text and export true numbers with display formats where safe. Prefer XLSX for long account numbers and leading zeros.

### Windows installation and three entry points

- **[Windows installer (recommended)](https://gridstruct.clayclay.cc/download)** — Run the Setup executable to install for your account only, without administrator rights. The default `%LOCALAPPDATA%\GridStruct-V2\` folder avoids OneDrive sync. Use the Start menu shortcuts or run a newer installer in place to upgrade without replacing `user-data/`.
- **[Portable ZIP](https://gridstruct.clayclay.cc/download/portable)** — For a USB drive or a custom location, extract the entire ZIP into a writable folder outside OneDrive. Keep `_internal/` alongside the executables. Both editions include Python.

[GitHub Releases](https://github.com/Clayprocess/GridStruct-v2/releases) also provides the installer, its `.sha256` checksum and the portable ZIP.

If a corporate security proxy such as Zscaler intercepts `.exe` downloads, command-line tools may receive no bytes even though `HEAD` requests succeed; downloading in a browser usually completes. For internal distribution, use a trusted share or ask IT to allow `downloads.clayclay.cc`, and verify the `.sha256` checksum from GitHub Releases. Avoid repeated short-timeout `curl` retries on affected machines.

| Executable | Purpose |
| --- | --- |
| `GridStruct-V2.exe` | Runs in the system tray and handles global shortcuts, captures and pins. |
| `GridStruct-Doc.exe` | Opens the standalone workbench without starting the tray app. |
| `GridStruct-Updater.exe` | Applies updates and handles recovery. The app invokes it when needed. |

Check for updates in Settings → About. After confirmation, the updater downloads only the required layers — application (`app`), recognition models (`models`) and shared libraries (`runtime`). If your old package predates the `GridStruct-Doc.exe` rename, disable startup, quit and extract a full ZIP into a new folder. Move `user-data` if needed, then recreate shortcuts and re-enable startup if desired.

For translation, download the separate pack directly in Settings → Offline Translation (with chunked Range resume from `downloads.clayclay.cc` and fallback to GitHub Releases) or import its ZIP locally.

### Privacy, network disclosure and code signing

Recognition, verification and translation work offline once the required models are installed. Only the following user actions contact external services.

- Checking for updates, confirming downloads or downloading the translation pack contacts `downloads.clayclay.cc`, GitHub Releases or a configured source.
- Opening help, project or policy links visits the project site or GitHub. Clicking an HTTP(S) QR link opens its destination in the default browser.
- Copying the feedback template or opening Teams adds a non-sensitive summary of the app version and build type, app and taskbar themes, offline translation installation status, OS version, CPU, logical thread count, memory and display specifications. It excludes usernames, hostnames, IP addresses, paths, processes and document contents. Copying only writes to the clipboard. Opening Teams passes the recipient and template to the Microsoft Teams launcher. The developer link pre-fills only a greeting. Review the message before sending it yourself. External sites may receive your IP address and request path.

The optional selection compatibility mode may temporarily copy selected text. Clipboard history can retain it even after the original clipboard is restored.

**No current release has been signed by SignPath Foundation.** See the [Code signing policy](https://github.com/Clayprocess/GridStruct-v2/blob/master/docs/CODE_SIGNING_POLICY.md) for signing scope, roles and privacy details.

### System changes, uninstallation and licensing

The app leaves system files unchanged. Enabling startup writes the `PixShot` value under `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` for the current user.

1. Disable startup in Settings → General and save to remove that value.
2. Save your work, close all document windows and quit from the system tray.
3. **Installed:** Uninstall GridStruct V2 in Windows Settings → Apps. The uninstaller keeps `user-data/`, including settings, recent paths, pinned content, glossaries and the translation pack. Delete it manually only if you no longer need it.
4. **Portable:** Move `user-data/` out first if you want to keep it, then delete the portable folder. Files saved elsewhere remain in place.

The [MIT license](LICENSE) covers project code. Libraries, icons and OCR models retain their [third-party licenses](THIRD_PARTY_NOTICES.md). The separate translation pack has its own terms for HY-MT3, llama.cpp and OpenMP. Check its licenses before redistribution.

## 中文

### 从截图核对到整份文档复核

只想核对几笔金额，可以把截图贴在桌面上，选中数字查看合计。要处理整份对账单，可以在工作台对照原图逐格修正，把合计差异和核对记录一起带入 Excel。

**开源模型在本机运行。** PP-OCRv6 small 识别扫描文字，SLANet-plus 辅助还原表格结构，可选的 HY-MT3 翻译包提供中英互译。识别和翻译都在本机完成，应用不会上传截图、文档、识别文字或译文。后续接入其他开源本地模型时，可沿用现有的识别结果和表格数据接口，复用校对与导出流程。

### 安装与增量更新

- **[下载 Windows 安装版（推荐）](https://gridstruct.clayclay.cc/download)**　运行安装包，无需管理员权限。默认只为当前用户安装到 `%LOCALAPPDATA%\GridStruct-V2\`，避开 OneDrive 同步。可从开始菜单启动「GridStruct V2」或「GridStruct 文档识别」，运行新版安装包即可原地升级，保留 `user-data/`。
- **[便携免安装版（ZIP）](https://gridstruct.clayclay.cc/download/portable)**　适合 U 盘或自定义目录。避开 OneDrive 等同步目录，完整解压到可写目录，保留同级的 `_internal/`。两个版本都无需另装 Python。

[GitHub Releases](https://github.com/Clayprocess/GridStruct-v2/releases) 同时提供安装包、对应的 `.sha256` 校验文件与便携 ZIP。

如果公司网络的安全代理（如 Zscaler）会审查 `.exe` 下载，命令行工具可能检测成功却一直停在 0 字节，改用浏览器通常可以下载完成。内部分发建议走内网共享或企业云盘，或请 IT 放行 `downloads.clayclay.cc`，并核对 GitHub Releases 提供的 `.sha256` 校验文件；受影响的电脑不要用 curl 短超时反复重试。

| 程序 | 使用场景 |
| --- | --- |
| `GridStruct-V2.exe` | 日常截图、贴图、录屏和划词翻译。启动后常驻系统托盘，右键托盘图标打开设置。 |
| `GridStruct-Doc.exe` | 独立打开识别工作台，也可把文件拖到程序图标上。关闭全部文档窗口后退出。 |
| `GridStruct-Updater.exe` | 由程序调用，负责应用更新和故障恢复。 |

在「设置 → 关于」手动检查更新。确认后，按需下载应用程序（`app`）、识别模型（`models`）、运行库（`runtime`）三层中需要更新的部分。

**旧版首次迁移**　如果原包的文档入口尚未更名为 `GridStruct-Doc.exe`，旧更新器无法识别新清单。请先关闭自启并保存，退出旧版，将完整包解压到新目录，按需迁移 `user-data`，再重新设置快捷方式和自启。

### 极速层

- **截图取数**　按 `Alt+1` 框选，按 `O` 打开快捷识别。双击识别文字复制整行，遇到表格可单独复制到 Excel。马赛克工具的二级菜单合并为「模糊 / 像素 / 纯色」纯图标切换。截图和图片贴图会在本机静默解码二维码。
- **贴图核算**　复制图片后按 `Alt+2`。新建图片贴图默认自动识别文字，完成后在后台检测表格。按住 `Shift` 拖选矩形区域，或用 `Ctrl+单击` 加选、取消同表单元格。选中至少两个数字后可点击求和值复制。数字与百分数混选时只显示计数。
- **录屏与翻译**　按 `Alt+4` 框选录制区域。在「设置 → 离线翻译」通过自有域名一键下载可选包（支持分块续传，不可达时回退 GitHub Releases）或导入本地 ZIP 后，可在其他应用选中文字，按 `Alt+T` 翻译。核对译文时请特别留意否定词、金额和单位。

### 专业工作台

截图框选后按 `T`，或用独立入口打开图片、多页 TIFF 或未加密的 PDF。所有入口都默认打开「文档」卡。左侧对照原图，右侧编辑识别结果，可按需展开译文。点击文档内的表格可直接进入「表格」卡精修，也可按 `Ctrl+Tab` 切换。

点击左上角文件夹按钮、按 `Ctrl+O` 或拖入文件即可打开图片或 PDF。当前窗口已有内容时，文件会在独立窗口打开，原窗口保留改字并继续识别。

扫描图片会自动检测局部红蓝印章和 0.5° 到 15° 的倾斜，识别和找表使用原图卡显示的画面。原图卡底部的橡皮擦可切换去章，纠偏图标可还原角度。切换前若有未导出的人工修改或确认，会先询问。电子 PDF 跳过自动处理。截图快捷识别仅在后台副本上去章，保留原截图。

1. **还原版面**　电子 PDF 优先直读可用文字层，扫描件使用 OCR。工作台前台优先让路，优先识别当前页并跨「文档 / 表格 / 译文」视图复用缓存结果。无框表结合留白、横线和多行对齐关系划分列，尽量把折行放回同一格。可手动调框、拖动网格线或合并单元格。
2. **核对差异**　低置信度文字、明细不全（提示合计无法完整验算）和合计不符统一记录为 `Finding`。按 `F8` 跳到下一处，按 `Ctrl+Enter` 提交修改或确认原值并跨页连续跳转。即使确认了原件上的错误合计，XLSX 仍保留红色底纹和确认说明。
3. **自动续表与冲突保护**　表头匹配或满足条件且无新标题、未遇总计行时自动接续跨页表格并去除重复表头；`单位：`、`币种：` 等伴随元信息不会误判为新标题。存在新增列、表头重复或无法唯一匹配时保持分表，并在表格卡显示轻量定位提示（可定位冲突列或关闭提示）。点击失败页码可跳转到该页，再点击「重试此页」单独重试。
4. **核对导出范围**　可等待全部识别完成，也可只导出已完成页。失败页会列出页码，确认后才跳过。部分导出的默认文件名带已完成页数和总页数。
5. **保留原值**　数值列按 Excel 真数值写入并保留显示格式（如千分位），复制表格和导出时防止疑似公式被执行。HTML 与 XLSX 对疑似公式和标识列按文本写入，纯文本和 CSV 在疑似公式前加单引号。长账号和前导零编号优先用 XLSX，避免打开 CSV 时被表格软件自动改写。

### 默认快捷键

全局快捷键可在「设置 → 快捷键」修改，升级保留已保存的组合。「识别文档」默认未绑定。编辑文字时，字母和数字用于输入。

| 场景 | 按键 | 操作 |
| --- | --- | --- |
| 全局 | `Alt+1` / `Alt+2` | 截图 / 从剪贴板贴图 |
| 全局 | `Alt+4` / `Alt+T` | 录制区域 / 划词翻译 |
| 截图 | `1`–`7` | 形状、画笔、线条、马赛克、文字、序号、橡皮擦，连按循环切换组内工具 |
| 截图 | `O` / `T` / `P` / `L` | 快捷识别 / 工作台 / 贴图 / 长截图 |
| 截图 | `R` / `Shift+R` | 复用上次选区 / 录制当前选区 |
| 截图 | `Enter` / `Ctrl+S` / `Esc` | 复制并结束 / 保存 / 先收起弹层，无弹层时取消截图 |
| 图片贴图 | `Ctrl+C` / `Ctrl+S` | 优先复制选中的单元格 / 保存图片 |
| 图片贴图 | `T` / `L` / `Space` / `1` / `2` | 置顶 / 锁定 / 标注 / 左旋 / 右旋 |
| 贴图 | `Esc` | 有单元格选区时先清除，再按关闭 |
| 工作台 | `F8` / `Ctrl+Enter` | 跳到下一处待核对项 / 提交或确认并跨页继续 |
| 工作台 | `Ctrl+1` / `Ctrl+2` / `Ctrl+3` | 展开或收起原图 / 结果 / 译文 |
| 工作台 | `Ctrl+Tab` / `Alt+←` / `Alt+→` | 切换文档与表格 / 上一页 / 下一页 |
| 工作台 | `Ctrl+O` / `Ctrl+S` | 打开文件 / 导出当前模式的结果 |
| 标注与工作台 | `Ctrl+Z` / `Ctrl+Y` / `Delete` | 撤销 / 重做 / 删除选中的标注、表格线或表框 |

### 隐私、联网与代码签名

模型就绪后可断网识别、核验和翻译。仅以下主动操作会访问外部服务。

- 检查更新、确认下载更新或下载翻译包时，访问 `downloads.clayclay.cc`、GitHub Releases 或自行配置的更新源。
- 打开说明、项目或政策链接时，浏览器访问项目站点或 GitHub。只有主动点击二维码中的 HTTP(S) 链接，才会交由默认浏览器打开目标网站。
- 点击“复制反馈模板”或“打开 Teams”时，模板自动附带非敏感摘要，包括版本与运行方式、应用和任务栏主题、离线翻译安装状态、系统版本、CPU、逻辑线程数、内存和屏幕规格，不含用户名、主机名、IP 地址、路径、进程或文档内容。复制只写入剪贴板。打开 Teams 时，启动页会收到收件人和预填模板，点击开发者姓名则只预填简短问候。请审阅确认后自行发送，勿附敏感信息。外部站点可能收到 IP 地址和请求路径。

划词翻译的兼容取词模式默认关闭。开启后，快捷键直接取词失败时可能临时复制选中文字。即使恢复了剪贴板，系统历史仍可能保留文字。截图打码也可能漏盖或留下可辨认的信息，分享前请逐项检查。

**当前已发布版本尚未由 SignPath Foundation 签名。** 签名范围、维护职责和隐私细节见 [Code signing policy](https://github.com/Clayprocess/GridStruct-v2/blob/master/docs/CODE_SIGNING_POLICY.md)。

### 系统变更与卸载

程序不修改系统文件。开启自启后，会在当前用户的 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` 下写入名为 `PixShot` 的字符串值，指向主程序。

1. 在「设置 → 常规」关闭开机自启并保存，程序会删除该值。
2. 保存工作，关闭所有独立文档窗口，再从系统托盘右键菜单退出。
3. **安装版**　从 Windows「设置 → 应用」卸载 GridStruct V2，保留 `user-data/` 里的设置、最近文件路径、贴图会话、词表和离线翻译包。该目录可能含原图和识别文字，确认无需保留后可手动删除。
4. **便携版**　如需保留上述数据，先将 `user-data/` 移出便携目录，再删除整个便携目录。另存到其他位置的文件不会随之删除。

### 从源码运行与测试

在 Windows 上使用 Python 3.10+。确认 `assets/models/` 包含 `PP-OCRv6_det_small.onnx`、`PP-OCRv6_rec_small.onnx` 和 `slanet-plus.onnx`。在仓库根目录打开 PowerShell，运行以下命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -X utf8 -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -X utf8 main.py
```

从托盘退出应用后运行自检。更多验证步骤见[贡献指南](CONTRIBUTING.md)。

```powershell
.\.venv\Scripts\ruff.exe check .
git diff --check
.\.venv\Scripts\python.exe -X utf8 tools/check_architecture.py
.\.venv\Scripts\python.exe -X utf8 -m pytest -q
.\.venv\Scripts\python.exe -X utf8 tools/check_shortcuts.py
```

### 许可

项目自有代码采用 [MIT 许可](LICENSE)。Qt/PySide6、PyInstaller、OCR 模型、图标和其他组件各自遵循上游许可，详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

可选翻译包独立分发，主项目 MIT 许可不覆盖其中的 HY-MT3、llama.cpp 和 OpenMP 运行库。使用与再分发前请核对包内的 `LICENSE-MODEL.txt`、`LICENSE-RUNTIME.txt`、`LICENSE-LLVM-OpenMP` 和 `SOURCES.json`。

<details>
<summary>开发者参考 · 模块边界</summary>

跨模块默认从各模块 `__init__.py` 导入公开接口；下表明确列出的公开子模块也可直接导入。

| 模块 | 职责 | 主要公开接口与边界 |
|---|---|---|
| `capture/` | 屏幕管理、桌面捕获、选区、吸附、截图流程、长截图 | `ScreenManager`、`DesktopCapture`、`ScreenFrame`、`ScreenshotFlow`、`LongShotFlow`、`ScreenShotWindow`、`RegionDetector`；将选区/拼接结果交给标注流程 |
| `record/` | 区域录屏 | `RecordFlow` |
| `dictionary/` | 离线英汉词典与财务术语 | `lookup`、`finance_entry` |
| `update/` | Windows 版更新与恢复 | `check_update`、`stage_update`、`handoff`、`recover_update` |
| `annotate/` | 标注画布、工具、样式和浮动工具条 | `AnnotationWindow`、`AnnotationCanvas`、`MarkStyle`、`FloatPanel`、`create_tool`；输出动作调用其他模块的公开接口 |
| `pin/` | 图片/文字贴图、窗口管理、会话保存恢复 | `show_pin`、`show_text_pin`、`show_pin_from_clipboard`、`restore_pins`、`save_pins`、`shutdown_pins`、`disable_click_through`；图片识别调用 OCR 接口 |
| `ocr/` | 原始证据和全文文档、本地推理、后台任务、复核对话框与文字层 | `stamp_regions`、`remove_stamps`、`OCREngine`、`OCRResult`、`OCRDocument`、`OCRController`、`OCRResultDialog`、`OCRReviewPane`、`OCRTextEdit`、`LAYOUTS`、`add_text_layer`、`format_text`；不包含表格/公式识别 |
| `recognition.py` | 组合文字文档和统一工作台 | `OCRResultDialog` 兼容旧调用，仍从 `ocr` 公开导出 |
| `table/` | PDF 文字直读、页面分栏与嵌表、表格网格分析、网格校对与表格导出 | `open_table`、`open_document`、`open_text_workbench`、`TableDialog`、`capture_layout`、`capture_tables`、`copy_capture_table`、`CaptureReference`、`selection_document`、`spreadsheet_text`、`summarize_selection`、`SelectionSummary`、`has_header`、`to_html`、`to_tsv`、`build_page_layout`（返回 `PageLayout`，含 `ColumnGroup`、`TextBlock`、`TableBlock`、`SourceSpan`）；文字框来自 `ocr` 的 `OCREngine`/`OCRResult`，网格与文档是纯数据（`table/model.py`） |
| `export/` | 截图图片保存 | `save_image`；当前支持 PNG/JPG；表格的 xlsx/CSV 导出在 `table/` |
| `translation/` | 截图识别卡片与工作台（文字、表格）的只读中英翻译 | `download_package()` 显式下载，`can_resume_download()` 只读检查，`discard_download()` 清除残件，`install_package(zip_path)` 默认安装至 `user-data/translation/<package_id>`，`is_installed` 仅查存在，`verify_install` 全量诊断，`use_install` 校验并持锁至服务退出，`uninstall_package` 卸载，`TranslationClient` 通过 `run_host()` 共享推理，用 `check_result(source, text)` 获取 `TranslationResult` 及差异提示，空闲 5 分钟释放 |
| `selection/` | Windows UIA 后台取词、圆标与悬浮卡 | `SelectionController.trigger()` 默认仅读 UIA，`trigger(hotkey=True)` 可按设置申请兼容复制，`dismiss()` 在截图前同步收起并取消任务 |
| `qml/` | Qt Quick 主题桥、共享控件、划词卡与设置视图 | `GeminiView`，通过上下文 `g` 消费设计 tokens |
| `settings/` | 设置窗口、便携 INI 和数据目录 | `SettingsDialog`、`get_settings`、`data_directory` |
| `tray/` | 托盘入口和 Windows 全局快捷键 | `create_tray`、`GlobalHotkey` |
| `styles/` | 设计 tokens 与主题 | `tokens`、`apply_theme`、`icon_source`、`tint_svg`；视觉值只定义在 `styles/tokens.py`，QSS 只写在 `styles/theme.py` |
| `ui/` | 通用图标、对话框与动效 | 两个入口在首次应用主题前调用 `install_theme_updates(app)`，窗口用 `subscribe_theme(slot)` 绑定 QObject 实例槽，立即同步并接收实际明暗模式（已初始化可传 `initial=False`）。图标与组件有 `workbench_icon`、`tinted_icon`、`painted_icon`、`paint_svg`、`BaseDialog`、`PreviewZoom`、`FloatingTools`、`ZoomBar`、`RecognitionModeBar`；公开子模块 `ui.motion` 提供共享动效，可直接导入。动作图标统一使用 [Google Material Symbols Rounded 离线 SVG](assets/icons/README.md)，QML 的 `GeminiIcon` 通过 `image://icons/<mode>/<role>/<key>` 复用 `icon_image` 物理像素渲染 |

设置窗口和划词卡用 PySide6 Qt Quick 和 Qt Quick Controls Basic，其余窗口沿用 Qt Widgets。Widgets 通过动态属性选择按钮样式，业务模块不直接写 QSS。

</details>
