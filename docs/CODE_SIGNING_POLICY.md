# GridStruct V2 代码签名、隐私与卸载政策

**计划接入 SignPath Foundation 免费开源代码签名，当前已发布版本尚未由该服务签名。**

SignPath Foundation signing is planned. No current release has been signed by this service.

## Code Signing Policy & Team Roles · 签名政策与团队职责

本项目由一人维护，以下职责均由同一人承担，没有独立的第二位批准者。

| 职责 Role | GitHub |
| --- | --- |
| 唯一作者 Author | [@Clayprocess](https://github.com/Clayprocess) |
| 代码审查者 Reviewer | [@Clayprocess](https://github.com/Clayprocess) |
| 签名批准者 Approver | [@Clayprocess](https://github.com/Clayprocess) |

所有维护者的 GitHub 和 SignPath 账号均须启用多因素认证（MFA）。非受信任外部贡献者的改动须经维护者审查后方可合入和申请签名。

One maintainer holds all three roles. MFA is required for all maintainer GitHub and SignPath accounts. The maintainer must review changes from untrusted external contributors before merging or requesting a signature.

## Build & Signing Scope · 构建与签名范围

仅以下由受信任的公开 [GitHub Actions 发布工作流](../.github/workflows/release.yml) 从本仓库源码构建的自有程序可申请正式签名。第三方 DLL、可选翻译引擎和外部提交的二进制文件均不在范围内。获批并实际启用签名后再添加官方署名与链接。

Only these project executables built by the trusted public GitHub Actions release workflow are eligible. Third-party DLLs, optional translation engines and externally supplied binaries are excluded.

- `GridStruct-V2.exe` — 截图与托盘主程序 / main application
- `GridStruct-Doc.exe` — 识别文档 / document recognition
- `GridStruct-Updater.exe` — 更新与恢复 / updater and recovery
- `GridStruct-V2-v<version>-Setup.exe` — Inno Setup 单用户安装包 / per-user Windows installer

[GitHub Releases](https://github.com/Clayprocess/GridStruct-v2/releases) 同时提供安装包、`.sha256` 校验文件和便携 ZIP。摘要仅供核对文件完整性，不是代码签名。

GitHub Releases provides the installer, its `.sha256` checksum and the portable ZIP. A checksum verifies integrity, not publisher identity.

## Privacy & Network Disclosure · 隐私与联网

截图、文档以及识别与翻译内容全部在本机离线处理，不上传。仅在用户主动执行以下操作时访问外部服务。

- 检查更新、确认下载更新或下载可选离线翻译包时，默认访问自有更新源 `downloads.clayclay.cc` 或 GitHub Releases。自行配置更新源时也会访问指定站点。
- 打开项目主页、使用说明或下载时，浏览器访问 `gridstruct.clayclay.cc` 或 `downloads.clayclay.cc`。打开源码或政策链接会访问 GitHub。
- 截图与贴图中的二维码均在本机离线解码。仅当用户主动点击二维码中的 HTTP(S) 链接时，程序才会交由系统默认浏览器打开该链接。目标网站适用其自身的隐私政策。
- 点击“复制反馈模板”或“打开 Teams”时，模板自动附带非敏感摘要，包括版本与运行方式、应用和任务栏主题、离线翻译安装状态、系统版本、CPU、逻辑线程数、内存和屏幕规格，不含用户名、主机名、IP 地址、路径、进程或文档内容。复制只写入剪贴板。打开 Teams 时，启动页会收到收件人和预填模板，点击开发者姓名则只预填简短问候。请审阅确认后自行发送，勿附敏感信息。

站点可能收到 IP 地址、请求路径等连接信息。GitHub、Teams 或自定义更新源对访问记录和主动提交内容的处理分别适用 [GitHub 隐私声明](https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement)、[Microsoft 隐私声明](https://privacy.microsoft.com/privacystatement) 或相应运营方的政策。

Screenshots, documents, OCR and translation content are processed offline and never uploaded by the app. User-initiated updates, optional downloads and links contact the project download site, GitHub or a configured source. QR codes in screenshots and pinned images are decoded offline on the device. Only when you click an HTTP(S) link in a QR code does the app open it in your default browser. Copying the feedback template or opening Teams adds a non-sensitive summary of the app version and build type, app and taskbar themes, offline translation installation status, OS version, CPU, logical thread count, memory and display specifications. It excludes usernames, hostnames, IP addresses, paths, processes and document contents. Copying only writes to the clipboard. Opening Teams passes the recipient and template to the Microsoft Teams launcher. The developer link pre-fills only a greeting. Review the message before sending it yourself. External services apply their own privacy policies.

## System Changes & Uninstallation · 系统变更与卸载

程序不会修改系统文件。安装版无需管理员权限，默认安装到 `%LOCALAPPDATA%\GridStruct-V2\`，在当前用户下创建卸载记录、开始菜单快捷方式及可选桌面快捷方式。覆盖升级保留 `user-data/`。便携版无需安装。

启用开机自启会在当前用户的 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` 下写入名为 `PixShot` 的字符串值，指向主程序。关闭时仅删除该值。

1. 在「设置 → 常规」关闭开机自启并保存。
2. 保存工作，关闭所有独立文档窗口，从系统托盘右键菜单退出程序。
3. 安装版：从 Windows「设置 → 应用」卸载 GridStruct V2。卸载会移除快捷方式与卸载记录，保留 `user-data/` 里的设置、历史、贴图、词表与离线翻译包。确认不再需要时可手动删除该目录。
4. 便携版：如需保留数据，先把 `user-data/` 移到目录外，再删除便携程序目录。另存到其他位置的文件不会随之删除。

No system files are modified. The installer needs no administrator rights. It defaults to `%LOCALAPPDATA%\GridStruct-V2\` and adds a per-user uninstall entry, Start menu shortcuts and an optional desktop shortcut. Disable startup to remove the current user's `PixShot` Run value, close document windows and quit from the tray. In-place upgrades and removal via Windows Settings → Apps preserve `user-data/`. Delete it separately to remove personal data. For the portable ZIP, move `user-data/` out first if you want to keep it, then delete the portable folder.

## Licensing Transparency · 许可说明

- 自有代码采用 [MIT 许可](../LICENSE)。Qt/PySide6 使用开源许可和动态链接的 Qt 库。PyInstaller 将主程序和文档入口打为共享运行库的目录包，将更新器打为单文件，适用其引导程序例外条款。上游 OCR 模型、RapidOCR、ONNX Runtime 等分别遵循各自许可，详见 [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)。
- 可选离线翻译包独立分发。HY-MT3 模型、llama.cpp 引擎及 OpenMP 运行库的使用与再分发须分别核对包内的 `LICENSE-MODEL.txt`、`LICENSE-RUNTIME.txt`、`LICENSE-LLVM-OpenMP` 和 `SOURCES.json`。主项目 MIT 许可不覆盖这些组件。

MIT applies to project code. Qt/PySide6, PyInstaller, OCR models and libraries retain their own licenses. The optional translation pack is distributed separately under its component licenses.
