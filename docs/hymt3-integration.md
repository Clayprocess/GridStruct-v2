# Hy-MT3 i1-Q3_K_M：指定模型接入与试用包

2026-12-04。Clay 指定社区 `Hy-MT3-1.8B.i1-Q3_K_M.gguf` 为本项目方案，替代 Qwen3-0.6B Q8_0 原型。本次只做定向契约/入口验证；按最新指令取消新增 A/B、性能和翻译质量实测，不为比较下载或运行完整模型。既有 UI 保持冻结，未改 #72/#73、正式质量门或 Windows 主线。

## 唯一模型包契约

`translation.package.CANDIDATE` 是默认服务和构包工具共同使用的唯一允许项；名字保留是为了兼容已有调用方，不提供多模型选择。包 ID 为：

```text
hy-mt3-1.8b-i1-q3_k_m-llama-b12927-win-x64-v1
```

| 资产 | 精确固定来源 | 大小 / SHA-256 |
|---|---|---|
| 社区权重 | [mradermacher固定revision](https://huggingface.co/mradermacher/Hy-MT3-1.8B-i1-GGUF/resolve/cd6e3cb93f4c2d90bcc474d1f2fd95ec2d52c2af/Hy-MT3-1.8B.i1-Q3_K_M.gguf) | 951023424 bytes / `41d295931796d3f82a24268646f87911b9dc360ebc1dc06fa310f0453e3a5a66` |
| 模型许可 | [官方base LICENSE.txt](https://huggingface.co/tencent/Hy-MT3-1.8B/resolve/3e6f986e50bc409f31168973183bf653b236174d/LICENSE.txt) | 9673 bytes / `974b62424d5627567283a4808181293e3ea53894cea7e75341d8e9f5f1b874cc` |
| Windows CPU运行时 | [llama-b12927-bin-win-cpu-x64.zip](https://github.com/ggml-org/llama.cpp/releases/download/b12927/llama-b12927-bin-win-cpu-x64.zip) | 25565576 bytes / `b69818710c098cb5bc8ea523916e9ea655d7247c1bd16a37853af6f81d5e018d` |
| 运行时许可 | [b12927 MIT LICENSE](https://raw.githubusercontent.com/ggml-org/llama.cpp/76500211950d5337bc5750df4dd98e8584ed1384/LICENSE) | SHA `94f29bbed6a22c35b992c5c6ebf0e7c92f13b836b90f36f461c9cf2f0f1d010d` |

权重 SHA 来自该文件公开 LFS pointer；本轮没有下载全件重新计算 SHA。只读取了目标固定文件前部元数据，未读取张量或运行模型。安装器/构包工具会对收到的完整文件重新计算 SHA，大小相同但内容变化仍拒绝。社区 README 舍入体积与文件 API 不一致时，以精确 LFS 文件记录为准。

Hy-MT3 官方 base 的许可是 Apache-2.0，应保留许可与适用归属/NOTICE；**不要沿用 Hy-MT1.5 的地域限制或把两个代际混为一谈**。llama.cpp 为 MIT，运行时归档另含 OpenMP 许可，原样保留。固定来源及许可明确不代表社区量化质量已验收。

旧 Qwen 包 ID 不会被新默认服务发现；旧包导入会被拒绝。保留用户旧安装，不删除、不覆盖、不自动迁移或回退。相同 Hy 包校验后复用；损坏包仍沿用暂存校验、替换失败回滚及取消机制。

## 模板与结束符适配

官方 [默认翻译指令](https://huggingface.co/tencent/Hy-MT3-1.8B/blob/3e6f986e50bc409f31168973183bf653b236174d/README.md) 采用单个 user 消息，不增加 system prompt：

```text
将以下文本翻译为{英语或中文}，注意只需要输出翻译后的结果，不要额外解释：

{原文}
```

不再追加 Qwen 的 `/no_think`、`<source_text>` 包装或数字保护提示。官方 Jinja 模板固定在服务常量中，每次任务写入临时文件并经 `--chat-template-file` 传给运行时；SHA为 `b7491ec0e9c869dfce20f2176758099bf248d979dd05530ede99deb21698acee`。单 user 渲染形态：

```text
<｜hy_begin▁of▁sentence｜><｜hy_User｜>{纯翻译提示}<｜hy_Assistant｜>
```

**指定社区文件存在 EOS 元数据差异。** 对该固定 SHA 的 GGUF 头部做静态解析得到：architecture=`hunyuan-dense`，`eos_token_id=3`，token 3 为 NORMAL `$`；而 token 120020 为 CONTROL `<｜hy_place▁holder▁no▁2｜>`，与官方 tokenizer/config 一致。仅换 Jinja 不能修复结束符，因此本适配显式传入：

```text
--override-kv tokenizer.ggml.eos_token_id=int:120020
```

这是只对指定权重和 b12927 的固定适配，不修改权重，不改变权重 SHA。b12927 的模型加载器优先取 override，vocab 构造 EOG 集合使用覆盖后的 EOS；原始 metadata dump 仍可能显示3，不能仅凭那段日志断言覆盖失效。目标未提供另一套 eot/eom/fim 终止 ID。源码链与元数据证明参数选择有依据，**实际模型终止行为仍待 Windows 最低运行验收**。

采样采用官方 README 的1.8B建议：temp0.7、top_p0.6、top_k20、repeat_penalty1.05；上下文8192、输出最多4096。generation_config 的 top_p0.8 与 README 不同，本契约明确选 README。取消 Qwen 的 presence_penalty1.5，设置 repeat_last_n=8192 覆盖当前上下文，固定 seed42。原 -1 参数在 b12927 completion 会以退出码1直接拒绝（Mac 同版本真实复现），因此改为明确的非负窗口，不改变模型或采样策略。CPU-only、4线程、输入预算、超时/取消、离线和不落内容日志等边界保持。

仍只接受固定 completion 的正常 EOG 末尾标记 ` [end of text]`；预算耗尽、空结果、无完整结束标记均报错，不把半句提供为成功译文。Hy 纯翻译出现 `<think>`（含空块）也拒绝，不再靠 Qwen 包装修补掩盖模板不匹配。

## Windows 联合试用包制作

根协调者负责下载/制作试用包；本会话未下载完整新权重、未打包 Windows 程序、未部署或发布。

1. 下载上表精确固定资产，保存模型/运行时许可的原始 bytes。运行时 ZIP 不解压改写后重压。
2. 在整合了本提交的源码中构造独立翻译包：

```powershell
python tools/build_translation_package.py --model Hy-MT3-1.8B.i1-Q3_K_M.gguf --runtime llama-b12927-bin-win-cpu-x64.zip --model-license LICENSE-MODEL.txt --runtime-license LICENSE-RUNTIME.txt --output hy-mt3-translation.zip
```

工具无网络代码，先验证资产哈希，再构造并完整试安装；已有输出拒绝覆盖。独立包约977MB（精确 ZIP 大小取构建结果）。包内仅 `package.json`、`model.gguf`、`runtime.zip`、`LICENSE-MODEL.txt`、`LICENSE-RUNTIME.txt`，package.json 为 schema1及上述 package_id。

3. 本次用户明确要求联合试用包带模型：将 `hy-mt3-translation.zip` 作为试用包的同级附件，例如 `models/hy-mt3-translation.zip`，连同导入说明和许可一并提供；无需修改安装器协议或联网下载。包文件不作为源码资产提交。
4. **仅在独立试用构建 checkout** 将 `translation/service.py` 的 `TRIAL_TRANSLATION_ENABLED = False` 改为 `True`。保持 `QUALITY_APPROVED = False`。普通入口的默认服务随之可用，无需给各 UI 调用点加临时逻辑；这是编译时试用标记，不提供用户设置或环境变量开启渠道。正式版源提交中两常量都为False。
5. 试用窗口点击现有“导入离线模型包”，选随包的模型 ZIP，后台完成校验与安装；下一次启动自动发现同包。默认安装目录：

```text
%LOCALAPPDATA%/GridStruct/translation/hy-mt3-1.8b-i1-q3_k_m-llama-b12927-win-x64-v1/
```

其中包含 `model.gguf`、原 `runtime.zip`、许可和展开的 `runtime/llama-completion.exe`。安装目录独立于便携程序；移动/更新主程序不重复下载。试用附件不是自动安装或自动下载，首次需导入。为 ZIP、暂存和可能的旧安装留足磁盘空间。

## 本轮验证与未验证

- 包/进程合成检查：固定模板 SHA、EOS覆盖参数、官方采样、坏包/错包/修复/取消/超时/截断与临时目录清理。
- 通过现有 OCRReviewPane → TranslationDialog 的真实 Qt 点击，使用真实 TranslationService/安装器/校验器和微型合成包，验证未装、坏包拒绝、旧 Qwen 不发现/拒导入、导入、复用、重建服务发现及复制。仅模型进程为合成脚本，不能代表真实翻译。
- 试用构建标记开启而 QUALITY_APPROVED 仍False时，普通服务构造能走入口；测试结束后默认门关闭且不访问模型目录。没有修改现有 UI 文件。

本轮没有新增 A/B、评分、性能测量、模型实载或全权重校验。官方公开结果不提供指定社区 Q3_K_M 与 Qwen3-0.6B Q8_0 的同口径分数，不得把 base 模型图表分数当社区量化实测分数。产品适配判断与真实质量评分分开。

Windows 试用构建仍需最低实际验证：全件哈希/安装、CPU与DLL加载、EOS覆盖后含美元符号文本不提前结束、正常停止和超长截断、取消、冻结EXE临时文件权限。此步骤用于接入可用性，不另行开展用户已取消的质量/性能比较；不要把本机合成测试当作这些检查已通过。
