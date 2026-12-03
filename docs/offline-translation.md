# 文字模式中英离线翻译：第一轮候选记录

2026-12-04：本文 Qwen3-0.6B 包、提示和采样仅为历史记录。当前唯一模型契约已改为用户指定的 [Hy-MT3 i1-Q3_K_M](hymt3-integration.md)，包含社区 EOS 差异适配及独立试用构建启用方法；旧 Qwen 包不自动迁移或删除。

后续产品主路径及默认关闭策略见 [原地 OCR 选区翻译](desktop-ocr-translation.md)。下文保留第一轮模型包和接口证据；当前默认不开放真实翻译。

日期：2026-12-02（Asia/Taipei）。隔离基线为 PR #72 head `806c240bdb9a118a8304abb670b5f304ba3c4a37`；同时核对 master `ca9d3da97f6721b614b6febb364fa242b2ecb8b8`。本改动不修改更新协议、不发布权重、不接生产下载域。合成句模型质量未通过、Windows 实机验收尚未完成，不能据此发正式版。

## 用户操作与数据边界

三个识别入口共用 `OCRReviewPane`。文字模式点击“翻译”，有选区时取选区，否则取当前编辑全文。窗口保存不可变字符串快照，明确显示选中文字或全文；中→英/英→中可切换；原文和译文只读，译文单独复制。原 OCR 证据、文字草稿、表格及撤销栈不写回。

导入和推理均在后台线程完成。单窗口操作互斥，同一进程多窗口共用一个推理/安装门闩，忙时立即提示。取消、Esc、关闭、父窗口销毁与应用退出会设置取消事件，子进程在 100 ms 轮询处停止；取消后的迟到结果不会显示。超时为 300 秒。Qt 操作不等待模型加载。不同 GridStruct 进程间不共用任务门闩，需在 Windows 多入口验收资源压力。

上限为 3000 个 Unicode 字符，另按包含提示词的 UTF-8 总字节数 3800 保守限制输入预算；长中文段落可能先触达字节预算，此时明确提示缩短选区，不截掉原文。模型窗口 8192 tokens，生成最多 4096 tokens，不做自动分段或摘要。

推理只运行经过校验的本地 `llama-completion.exe`，无服务监听、无下载请求、无远程推理。原文通过任务临时目录中的 UTF-8 文件传给 `-f`，不进入命令行参数；结束/失败/取消后删除，不启用 prompt cache 或内容日志。崩溃或断电时临时目录可能残留，不能声称磁盘永不出现原文。继承的 `LLAMA_*` / `GGML_*` 环境覆盖被清除。

## 安装发现与复用协议（仅翻译模块）

默认根目录是 `%LOCALAPPDATA%/GridStruct/translation/`，与便携程序所在目录独立。固定候选装在 `<package_id>/`，没有主程序 ZIP 内的权重或运行时，也不修改主程序的更新协议。升级后相同用户/相同 package ID 自动发现。UI 发现仅做文件存在检查，不在主线程哈希；每次翻译前后台重新验证权重、运行时 ZIP、许可及全部展开运行时文件，不仅信标记或 mtime。

本轮只接受一个固定 Windows x64 CPU 候选；没有多模型选择。macOS 只承担开发检查，默认产品服务拒绝安装/执行 Windows 包。兼容未来版本须通过代码审核更新固定描述，离线包自己不能添加受信权重、运行时或执行命令。

ZIP 根目录严格为以下五个文件，全部其他路径拒绝：

- `package.json`：仅 `{"schema": 1, "package_id": "qwen3-0.6b-q8_0-llama-b12927-win-x64-v1"}`。
- `model.gguf`：下述固定官方 Qwen 权重。
- `runtime.zip`：下述固定官方 CPU x64 运行时 ZIP，原样保留。
- `LICENSE-MODEL.txt`：固定官方 Qwen LICENSE 原始 bytes。
- `LICENSE-RUNTIME.txt`：固定 llama.cpp MIT LICENSE 原始 bytes。

导入检查大小、路径、重复项、符号链接及 SHA-256，在同卷暂存目录完成校验后发布。已有有效安装仍校验新包后才复用。损坏安装只在新包完整校验后备份并替换，发布失败恢复旧目录；中途取消不会覆盖旧安装。需要同时容纳 ZIP、旧安装和暂存内容，约 2–3 GB 可用空间是实际操作前应检查的范围，不是精确峰值保证。

## 固定候选来源与许可

候选是为了验证可加载接口，**不代表翻译质量合格或推荐进入生产**。Hy-MT 另见[模型研究报告](offline-translation-models.md)：Q4 已暴露负号/术语错误，1.25bit 需要未合并 STQ 内核，地域与再分发条件也尚不适合本轮直接内置。

| 内容 | 固定来源 | 字节数 / SHA-256 |
|---|---|---|
| Qwen3-0.6B Q8_0 | [官方 revision 23749fef…](https://huggingface.co/Qwen/Qwen3-0.6B-GGUF/tree/23749fefcc72300e3a2ad315e1317431b06b590a)，`Qwen3-0.6B-Q8_0.gguf` | 639446688 / `9465e63a22add5354d9bb4b99e90117043c7124007664907259bd16d043bb031` |
| Windows CPU x64 runtime | [llama.cpp b12927](https://github.com/ggml-org/llama.cpp/releases/tag/b12927)，commit `76500211950d5337bc5750df4dd98e8584ed1384`，`llama-b12927-bin-win-cpu-x64.zip` | 25565576 / `b69818710c098cb5bc8ea523916e9ea655d7247c1bd16a37853af6f81d5e018d` |
| 模型 LICENSE | [Qwen 官方 LICENSE](https://huggingface.co/Qwen/Qwen3-0.6B-GGUF/blob/23749fefcc72300e3a2ad315e1317431b06b590a/LICENSE) | `5de36594c10839788a8c589443a8ef9d8b8d17c65a1b5807206ae037fc36c6bd` |
| 运行时 LICENSE | [llama.cpp MIT LICENSE](https://github.com/ggml-org/llama.cpp/blob/76500211950d5337bc5750df4dd98e8584ed1384/LICENSE) | `94f29bbed6a22c35b992c5c6ebf0e7c92f13b836b90f36f461c9cf2f0f1d010d` |

Qwen 权重 Apache-2.0、llama.cpp MIT 允许符合条款的再分发，保留协议与适用版权/归属/NOTICE。原 runtime ZIP 同带 LLVM OpenMP LICENSE；安装器不删除。模型授权与质量验收是两件事。Hy-MT 的 Tencent HY Community License 有 EU/UK/KR 排除、提供者披露、NOTICE、AUP、MAU 等条件，不能误标为 Apache。未核实许可的包不接受安装。

独立包构造只读本地资产，无联网下载或发布动作：

```powershell
python tools/build_translation_package.py --model Qwen3-0.6B-Q8_0.gguf --runtime llama-b12927-bin-win-cpu-x64.zip --model-license qwen-license.txt --runtime-license llama-license.txt --output candidate-translation.zip
```

此工具先验证固定 SHA，再构造 ZIP 并完整试安装验证，已有输出拒绝覆盖。生成约 665 MB 的独立包；“约 500 MB”是目标，未为体积牺牲版本和许可确认。

## 推理适配器与验证边界

固定 b12927 的 `llama-cli` 有交互 banner，因此使用 `llama-completion`。实际 `--help` 和 Hy 运行验证了 `--offline --jinja --single-turn --simple-io --no-display-prompt --reasoning off` 等参数。CPU 强制为 `--device none -ngl 0 --no-op-offload --no-kv-offload --fit off -t 4`；采样遵循 Qwen 非思考模式 temp .7、top-p .8、top-k 20、min-p 0、presence-penalty 1.5、固定 seed 42，提示末尾 `/no_think`。

completion 生成预算耗尽仍返回 0；固定源码 [EOG 分支](https://github.com/ggml-org/llama.cpp/blob/76500211950d5337bc5750df4dd98e8584ed1384/tools/completion/completion.cpp#L928)会输出末尾 ` [end of text]`。没有该末尾标记按未完整生成失败，禁止复制；正常输出剥离标记。真实 Qwen 非思考模式仍输出的空 `<think>` 块会被去除；非空思考内容拒绝当作译文展示。此为固定版本文本协议，非结构化 finish_reason；未来换运行时须重新验证，不能静默更换 exe。

已完成：

- `python tools/check_translation_package.py`：101 项断言，微型合成包/假进程验证校验、路径、修复/回滚、取消/超时、截断/失败、互斥、原文临时文件清理。
- `tools/check_translation_ui.py`：合成原文+假服务；选区/全文、快照、双向、复制、缺模型/失败、安装与翻译取消、Esc/父窗口销毁、迟到回调、主题截图。
- 原有 `tools/check_recognition_workbench.py` 七组、`tools/check_ocr_review.py` 通过；Python 编译与 diff 空白检查通过。
- 新窗口与工作台明暗离屏截图实际查看；不是 Windows 可见桌面实测。

UI 验证复用历史只读 Python 3.14 / PySide6 6.12.0，`PYTHONDONTWRITEBYTECODE=1`；所有测试数据与截图在本会话目录。

尚需 Windows x64 实机：实际 CPU 指令/内存/冷启动/热推理，中文路径，空间不足/只读目录，导入修复，主程序换目录后的发现，多窗口和双入口并发，取消/退出，Windows frozen EXE 的 DLL 加载来源、Defender、输入法与剪贴板。[PyInstaller](https://pyinstaller.org/en/stable/common-issues-and-pitfalls.html#launching-external-programs-from-the-frozen-application) 的 `SetDllDirectoryW` 会被子进程继承；[Microsoft DLL 顺序](https://learn.microsoft.com/en-us/windows/win32/dlls/dynamic-link-library-search-order)中 runtime EXE 自身目录在该目录之前，本轮未见实际冲突，不为猜测全局切换进程 DLL 路径而干扰并行 OCR。必须在打包后的 Windows 程序验证，Mac 模拟不能替代。

未拿到曾让 Marian 失败的脱敏样本：保留为 Clay 待验收，当前没有质量过线结论。

真实产品适配器已用固定 macOS CPU runtime 和 Qwen 权重执行相同 8 句；金额负号、否定、日期和术语仍有实质错误。此候选只用于集成/安装验证，当前不推荐用于实际办公翻译；不能靠提示词承诺保真。

本地独立候选 ZIP 构造和完整暂存安装校验已通过：665025496 bytes，SHA-256 `70d95f21c5496ec8371e9caf63cb1661d8de7942733ede8225ac4d3dfd570654`。此项在 macOS 上校验 Windows 文件，不执行 Windows EXE，不等于目标安装验收；未对外分发该权重包。
