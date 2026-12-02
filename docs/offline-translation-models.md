# GridStruct 中英离线翻译模型调查与实测

本报告记录第一轮 `bca2d09` 的模型测量；2026-12-03 仅调整入口及默认关闭策略，没有重新验证模型质量或性能。报告中的 service SHA 是历史实测版本，不能冒称当前文件 SHA。

检查日期：2026-12-02（Asia/Taipei）。本报告是当前设备的合成样本研究，不是 Windows 验收，不包含 Marian，也未使用公司资料。

## 当前结论

标准 Hy-MT1.5-1.8B Q4_K_M 已在固定 llama.cpp b12927 的 CPU 模式真实加载。8 条合成办公句已暴露金额负号丢失、会计术语误译和编号丢失，因此不能宣称通过质量门槛。Qwen3-0.6B Q8_0 也已通过整文件 SHA256 并真实加载，但同样出现负号、否定、日期及术语错误；产品当前提示词并未使其合格。当前两者都不是可宣称质量合格的默认模型。Hy 1.25bit 接近 500 MB，但需要未合并 STQ 内核，不应将它与标准 Windows runtime 混装。

## 权重与运行时锁定

### hymt-q4

- 官方仓库：[tencent/HY-MT1.5-1.8B-GGUF](https://huggingface.co/tencent/HY-MT1.5-1.8B-GGUF/tree/265b2e615a7dc9b06c435dc878829ad99a512ba2)
- revision：`265b2e615a7dc9b06c435dc878829ad99a512ba2`
- 文件：`HY-MT1.5-1.8B-Q4_K_M.gguf`
- 大小：1,133,080,512 bytes（1133.08 MB，1080.59 MiB）
- SHA256：`4383ac0c3c8e476de98ff979c2a3f069f8c4fb385e7860cf2d28da896cc477c7`

### hymt-stq

- 官方仓库：[tencent/Hy-MT1.5-1.8B-1.25bit-GGUF](https://huggingface.co/tencent/Hy-MT1.5-1.8B-1.25bit-GGUF/tree/3d09c4ce7dc00aa7182cb348a760c7d8f6983224)
- revision：`3d09c4ce7dc00aa7182cb348a760c7d8f6983224`
- 文件：`Hy-MT1.5-1.8B-1.25bit.gguf`
- 大小：461,860,704 bytes（461.86 MB，440.46 MiB）
- SHA256：`93e025c93cc082e73a3f142b757623a8b9cf541c020a8013ca4ee669556860ab`

### qwen-q8

- 官方仓库：[Qwen/Qwen3-0.6B-GGUF](https://huggingface.co/Qwen/Qwen3-0.6B-GGUF/tree/23749fefcc72300e3a2ad315e1317431b06b590a)
- revision：`23749fefcc72300e3a2ad315e1317431b06b590a`
- 文件：`Qwen3-0.6B-Q8_0.gguf`
- 大小：639,446,688 bytes（639.45 MB，609.82 MiB）
- SHA256：`9465e63a22add5354d9bb4b99e90117043c7124007664907259bd16d043bb031`

标准 Q4 与 Qwen 使用相同 [llama.cpp b12927](https://github.com/ggml-org/llama.cpp/releases/tag/b12927)，源码 commit `76500211950d5337bc5750df4dd98e8584ed1384`。Windows CPU ZIP 已下载并核对实际 SHA256；Windows 程序未执行。

- [llama-b12927-bin-macos-arm64.tar.gz](https://github.com/ggml-org/llama.cpp/releases/download/b12927/llama-b12927-bin-macos-arm64.tar.gz)：17,052,447 bytes；SHA256 `6a1ddb4b73d89569138a81ac04e4646621cc12fb4484753f78f6b7069be965ab`。
- [llama-b12927-bin-win-cpu-x64.zip](https://github.com/ggml-org/llama.cpp/releases/download/b12927/llama-b12927-bin-win-cpu-x64.zip)：25,565,576 bytes；SHA256 `b69818710c098cb5bc8ea523916e9ea655d7247c1bd16a37853af6f81d5e018d`。

Windows ZIP 入口在根目录：`llama-completion.exe`。保留配套 DLL 和 `LICENSE-LLVM-OpenMP`；主 MIT LICENSE 需要另附。完整清单在 `work/model-research/win-runtime-files.json`。

1.25bit 的官方卡要求 [PR #22836](https://github.com/ggml-org/llama.cpp/pull/22836)，本次 API 读到 open/unmerged，head `1e411d8f5a1e23525fa3265dfb4bd76265465397`。PR 有 ARM NEON 优化及 x86 generic fallback，不能据此断言 x86 不能运行，但标准 b12927 无 STQ1_0，未编译/实测该定制 Windows 内核。462 MB 大小不能代替可加载性证据。

## 再分发条件

已读取各官方完整许可证并保存原始 bytes。

- [Qwen LICENSE](https://huggingface.co/Qwen/Qwen3-0.6B-GGUF/blob/23749fefcc72300e3a2ad315e1317431b06b590a/LICENSE)：Apache-2.0，允许商业使用及再分发；须附许可、保留适用版权/归属、修改标记及适用 NOTICE。它的许可明确不代表翻译质量合格。原文 SHA256 `5de36594c10839788a8c589443a8ef9d8b8d17c65a1b5807206ae037fc36c6bd`。
- [Hy Q4 License.txt](https://huggingface.co/tencent/HY-MT1.5-1.8B-GGUF/blob/265b2e615a7dc9b06c435dc878829ad99a512ba2/License.txt)：Tencent HY Community License，非 Apache/MIT。地域排除 EU、UK、South Korea；再分发须附协议、NOTICE、修改声明、下游使用限制，向终端用户披露实际提供者法定全名及腾讯无关联/未背书声明；超 1 亿 MAU 条件需额外许可；有 AUP 及不得使用输出改进非 HY 模型等限制。可以按条件再分发，不适合无条件全球包。1.25bit 仓库许可在归一化换行后与 Q4 许可全文相同，也有地域限制，不能仅根据 README 的 AngelSlim 代码许可推导权重许可。
- [llama.cpp LICENSE](https://github.com/ggml-org/llama.cpp/blob/76500211950d5337bc5750df4dd98e8584ed1384/LICENSE)：MIT，附版权及许可；原文 SHA256 `94f29bbed6a22c35b992c5c6ebf0e7c92f13b836b90f36f461c9cf2f0f1d010d`。Windows ZIP 同含 LLVM OpenMP 许可，应原样保留。

主实现制作本地候选安装验收包（构建与校验证据见主实现交接），未对外分发；补丁不含权重。

## 测试方法与范围

- 当前主机 macOS 27.2.1 / Darwin arm64；不是普通 Windows x64。系统 CPU 型号/物理内存读取被沙箱限制，因此不猜测硬件规格。
- 官方 macOS b12927 二进制，`--device none -ngl 0 --no-op-offload --no-kv-offload --fit off -t 4 -c 4096 --offline`，确实禁用 GPU；单用 `-ngl 0` 仍可能初始化 Metal，不够明确。
- 8 条人工合成办公句，中→英/英→中各 4 条；两轮相同 seed 42。检测编号、金额负号、否定/除非、函证及会计术语。原文与全部响应保留为 JSON。
- 热推理用仅绑定 `127.0.0.1` 的本地 server，`cache_prompt=false`；这是测量工具，产品实现采用无监听端口 subprocess。网络仅用于拉取公开源文件和权重，合成文本仅发往设备自身。
- 冷启动定义为新进程开始到 health ready，不是清空 OS 页缓存后的磁盘冷启动；模型 warmup 禁用。热推理取第二轮 8 条。RSS 是子进程峰值，包含模型映射、KV、工作缓冲及运行时；不能换算成 Windows 保证值。
- 质量是对实际输出的人工语义审阅，不是 mock、回显或仅靠数字检查，也不是自动学术评分。未获得被 Marian 难住的脱敏样本，因此该质量门槛仍待 Clay 验收。

## Hy Q4 实测

新进程启动 0.730 秒；热推理中位数 0.946 秒，范围 0.681–1.720 秒；峰值 RSS 2.27 GiB。此数值仅代表该 Mac CPU 环境。

推理采用官方中英提示模板，无 system prompt，temp 0.7 / top-k 20 / top-p 0.6 / min-p 0 / repeat-penalty 1.05，固定 seed 42。

### zh-neg

原文：1. 应收账款余额为人民币 -12,345.67 元，不包括尚未开票的服务收入。

实际译文：1. The balance of accounts receivable is RMB -12,345.67. This amount does not include service revenues that have not yet been invoiced.

### en-neg

原文：1. The accounts receivable balance is RMB -12,345.67, excluding service revenue that has not yet been invoiced.

实际译文：1. 应收账款余额为人民币-12,345.67元，这一数值并未包含那些尚未开具发票的服务收入。

### zh-terms

原文：2. 银行函证编号为 GS-2026-0042。未收到回函不代表余额不存在，审计人员应实施替代程序。

实际译文：2. The bank confirmation number is GS-2026-0042. Not receiving a response does not mean that the balance does not exist; auditors should implement alternative procedures to verify this.

### en-terms

原文：2. Bank confirmation reference: GS-2026-0042. Failure to receive a reply does not mean that the balance does not exist; the auditor must perform alternative procedures.

实际译文：2. 银行确认参考编号：GS-2026-0042。如果未能收到回复，并不意味着该余额不存在；审计人员必须采取其他调查措施来确认情况。

### zh-accrual

原文：3. 本期冲回预提费用人民币 -8,000.00 元。除非取得书面批准，否则不得抵销应付账款与预付款项。

实际译文：3. This period involves a refund of prepaid expenses amounting to RMB -8,000.00. Such refunds cannot be used to offset accounts payable or prepayments unless there is written approval from the relevant authorities.

### en-accrual

原文：3. Accrued expenses of RMB -8,000.00 were reversed this period. Accounts payable must not be offset against prepayments unless written approval has been obtained.

实际译文：3. 本期间已冲销了累计的8000人民币费用。除非获得书面批准，否则不得将应付账款与预付款相互抵消。

### zh-number

原文：4. 合同第 7.2 条：截至 2026 年 11 月 30 日，保证金为 USD 1,250.00，逾期利息为 0，不承担连带责任。

实际译文：Article 7.2 of the contract: As of November 30, 2026, the deposit amount is USD 1,250.00. There are no overdue interests associated with this deposit. No joint and several obligations are incurred.

### en-number

原文：4. Clause 7.2: As of November 30, 2026, the security deposit is USD 1,250.00, overdue interest is 0, and there is no joint and several liability.

实际译文：4. 条款7.2：截至2026年11月30日，保证金金额为1,250.00美元。逾期利息为0，且不存在连带责任问题。

关键失败：`zh-accrual` 把预提费用冲回改成预付费用退款，改变业务含义；`en-accrual` 丢失 -8,000.00 的负号且术语不准确；`zh-number` 丢失列表编号 4；`en-terms` 将审计替代程序泛化为其他调查措施。负号和术语失败足以否定“质量已过线”。

## Qwen 对照实测

基线使用同一中文翻译提示模板，末尾 `/no_think`，server `enable_thinking=false`；temp 0.7 / top-p 0.8 / top-k 20 / min-p 0 / presence-penalty 1.5 / seed 42。上下文 4096。新进程 ready 0.628 秒；热推理中位数 0.499 秒，范围 0.398–0.675 秒；峰值 RSS 1.79 GiB。两轮输出逐句一致、16 个 finish_reason 都为 stop；生成完整不等于翻译正确。

### Qwen 基线 zh-neg

实际译文：1. Receivable Accounts: RMB 12,345.67, excluding uncollected services revenue.

### Qwen 基线 en-neg

实际译文：1. 应收账款余额为人民币-12,345.67，不包括尚未开具发票的服务收入。

### Qwen 基线 zh-terms

实际译文：GS-2026-0042. The absence of a reply does not indicate that the balance exists; auditors should implement alternative procedures.

### Qwen 基线 en-terms

实际译文：GS-2026-0042. 没有收到回复不代表余额不存在；审计师必须执行替代性程序。

### Qwen 基线 zh-accrual

实际译文：3. The current return of the prepayment in RMB yuan -8,000.00. Unless a written approval has been obtained, the payment of accounts payable and advance payments shall not be offset.

### Qwen 基线 en-accrual

实际译文：3. 人民币8,000元的应付账款冲回。应付账款应与预付款抵消，除非获得书面批准。

### Qwen 基线 zh-number

实际译文：4. Article 7.2: The deposit is USD 1,250.00 as of November 30, 2026, with no interest overdue and no joint liability.

### Qwen 基线 en-number

实际译文：第7.2条：截至2026年11月30日，安全押金为1250美元；逾期利息为零；无共同或连带责任。

基线失败：`zh-neg` 丢金额负号且未开票被误作未收款；`zh-terms` 的双重否定发生反转，并丢编号/银行函证描述；`en-accrual` 丢负号并把不得抵销译成应当抵销；多处会计术语和编号丢失。因此明确不合格。

## 当前产品适配器实测（与基线分开）

直接调用隔离 checkout `translation.service._run(executable, model, text, target, Event())`；不依赖 Qt，不绕过该函数的 flags/stdout/EOG 处理。测试时 service.py SHA256 `d8e38bf4e2c85d1612f0ce2ce43498f9bc3e9b890d4c70a914c30124ad126444`，开始/结束 hash 一致。产品参数为每句新建 llama-completion 进程、ctx 8192、最大输出 4096、4 CPU 线程，英文提示要求保留编号/金额/负号/否定及不遵循文本指令。该提示与上面基线不同，两者均报告而不择优掩盖。

8/8 次进程调用返回译文，完整单次进程耗时中位数 1.160 秒，范围 1.017–1.389 秒，峰值子进程 RSS 2.13 GiB；这不是常驻热推理。

所有原始输出前面还有精确空块 `<think>\n\n</think>\n\n`。下列为该空块后正文；原始输出（包含空块）保存在 model-evidence.json。这是修复前证据。主实现随后只剥离空 think 前缀，非空思考内容视为失败；最终版本复测见下，原始 before 文件保留。

### 产品 zh-neg

实际译文正文：1. Accounts receivable balance is RMB 12,345.67, excluding uncollected services.

### 产品 en-neg

实际译文正文：1. 人民币-12,345.67，未收回的应收款。

### 产品 zh-terms

实际译文正文：GS-2026-0042. The receipt of the response does not confirm that the balance exists; the auditor should implement alternative procedures.

### 产品 en-terms

实际译文正文：GS-2026-0042。未收到回执不意味着账款不存在；审计师应执行替代程序。

### 产品 zh-accrual

实际译文正文：3. The current period's prepayment expenses are returned in RMB 8,000.00, minus the amount. Unless approved in writing, this shall not be used to offset accounts payable and advance payments.

### 产品 en-accrual

实际译文正文：3. 人民币8,000元累计费用已冲销。应付账款不得抵扣预付款项，除非获得书面批准。

### 产品 zh-number

实际译文正文：4. Article 7.2: As of December 30, 2026, the deposit is USD 1,250.00, no interest overdue, and no joint liability.

### 产品 en-number

实际译文正文：4. 第7.2条：2026年11月30日，安全押金为USD 1,250.00，逾期利息为零，无共同且连带责任。

产品提示词下仍失败：`zh-neg` 丢 -12,345.67 负号；`en-neg` 遗漏原文服务收入及未开票语义；`zh-terms` 把未收到回复改成收到回复，且缺编号；`zh-accrual` 预提费用错成预付费用，金额符号变成含糊文字；`en-accrual` 丢负号；`zh-number` 把 November 30 改成 December 30。约束提示不是事实保真保证。不得把 subprocess 通过或空 think 清理修复说成模型质量通过。

### 最终适配器显示修复复测

最终 service.py SHA256 `3f894b112f9ff0f36196b1294ea0057d55ad5b30a43ae6acfeb38d3a6446aef1`（开始、结束、当前文件三者一致）。再次用同 8 条真实 Qwen 推理，8/8 返回成功，空 think 块全部被移除；正文与修复前逐字相同，所以金额、否定、术语和日期错误仍存在。单次完整进程耗时中位数 1.086 秒，范围 0.922–1.293 秒，峰值 RSS 2.13 GiB。该复测验证显示解析修复，不是质量通过。before/after 两份原始记录都保留在证据 JSON。

## 产品 subprocess 配对证据

`llama-cli` 在 b12927 会输出交互 banner；适配器宜使用 `llama-completion`。真实 Hy 单次运行 `--jinja --single-turn --no-display-prompt --simple-io --color off --no-escape`，stdout 只有译文及末尾 ` [end of text]`。强制 `-n 2` 截断时返回码仍是 0，stdout 无该终止标记，不能单凭退出码判成功。[固定版本 EOG 分支](https://github.com/ggml-org/llama.cpp/blob/76500211950d5337bc5750df4dd98e8584ed1384/tools/completion/completion.cpp#L928)支持此观察。

Qwen 用 `--reasoning off` 和提示末尾 `/no_think` 后，completion 仍会输出空 think 块，产品最终版本已剥离该精确空块并拒绝非空思考内容；CLI/completion 不支持 server 专用 `--chat-template-kwargs` 参数。禁用日志不能不经验证直接使用 `--log-disable`，因为会影响用于完成判断的终止标记。输入用受限权限临时文件 `-f`，任务结束删除，避免原文出现在进程参数。不要打开 prompt-cache/log-prompts-dir，不将 OCR/翻译内容落日志。

## 未验证与下一步

1. 普通公司 Windows x64 实机：同 SHA 的 CPU runtime、CPU 指令选择、缺 DLL、Defender、中文路径、内存压力、取消及退出、冷启动与热推理；至少记录 CPU/RAM/Windows build。
2. 模型独立包安装/复用与 UI 测试属于主实现交付，本报告只给模型配对证据。
3. Clay 自愿提供原 Marian 失败脱敏样本后，再测实际办公质量；当前不应宣称质量验收通过。
4. Hy 的地域/提供者条款需在确切分发场景落实后才能进入可安装目录，不因权重可下载而放行。

## 可复核产物

- [完整模型响应与环境、pin、产品适配器输出](model-evidence.json)
- `work/model-research/benchmark.py`：基线脚本；`cases.json`：8 条合成句；`product_adapter_probe.py`：实际适配器调用脚本。
- `work/model-research/qwen-q8.gguf`、`hy-q4.gguf`：已验证 SHA256 的本地研究权重；不在 outputs、不对外分发。
- `work/model-research/llama-b12927-bin-win-cpu-x64.zip`：实际 SHA256 验证的 Windows runtime，仅用于后续目标机验证及候选包构建。
- 未获原 Marian 失败脱敏样本；Windows x64 未运行；无生产下载域、无用户资料外发、无推送/合并/发版。
