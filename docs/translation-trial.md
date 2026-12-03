# 联合试用包：内置离线翻译模型

本说明仅适用于 `trial/windows-3212903` PR 构建。不是正式发布，也不代表翻译质量通过；金额、否定、日期与专业术语仍需人工核对。模型为用户指定 Hy-MT3-1.8B 社区 i1-Q3_K_M，运行时为 llama.cpp b12927 Windows CPU x64。

## 使用

完整解压 ZIP 到可写目录，保留两个 EXE、`_internal`、`translation` 的相对位置。主程序和“识别文档”程序共用 `translation/<package_id>/model.gguf` 一份权重。此试用版本默认从 EXE 旁发现，不需要导入，也不复制到 `%LOCALAPPDATA%`；运行过程没有模型下载功能。移动程序时移动整个文件夹。程序配置与贴图仍保存在 `user-data`。

原地截图 OCR 完成后，在文字卡选择一段合成文字，点击“翻译”，待译文出现后可复制。表格入口也保留 04 的选区翻译功能。翻译不会替换原 OCR 证据或表格值。模型缺失/损坏会报错，不能靠联网补齐或自动回退其他模型。现有手动导入只用于修复同一固定包；正常试用无需导入。

`translation` 下保留原始 `LICENSE-MODEL.txt`（Hy-MT3 Apache-2.0）、`LICENSE-RUNTIME.txt`（llama.cpp MIT）、原 runtime ZIP 与解压后的原始许可/DLL。`SOURCES.json` 记录社区量化来源、固定 revision、下载地址和全件 SHA，未修改权重；EOS 修正仅通过加载参数进行。来源契约见 `docs/hymt3-integration.md`，其中旧的“随附 ZIP 后手动导入”步骤在本联合试用包由本说明取代。

## 唯一构建入口

文件仍是 `.github/workflows/release.yml`，显示名称为 `translation-trial-build-only`。本分支仅有 `pull_request` 事件，只允许同仓库 head=`trial/windows-3212903`；检出并再次核对 PR head 的精确 SHA。无 push/tag/release/workflow_dispatch 入口、无写权限、无发布步骤。协调者负责 GitHub 写入；本分支工作流和试用开关不能移入正式 master。正式 04 保持两个 gate 为 False；本分支只把 TRIAL 开启。

构建命令由上述 runner 执行：

```powershell
python tools/trial_translation_bundle.py --check-event
python tools/check_translation_trial.py
python tools/build_portable.py --trial-translation --output dist/translation-trial
```

构建工具在 runner 下载固定公开文件并校验 SHA/大小，直接放入最终目录；GGUF 不嵌入 EXE、不提交 Git、不再嵌套同权重模型 ZIP。外层 portable ZIP 使用 ZIP64，权重不压缩；Actions artifact `compression-level: 0`。压缩前和 ZIP 回读均核对内容，旁附整个 ZIP 的 SHA-256。旧 #73 artifact 不删除，新 artifact 使用独立名称及完整 head SHA。

## 独立最小 Windows CPU smoke

在 Windows x64 上用新 checkout（无既有 `user-data`），安装 `requirements.txt`。`MODEL_ROOT` 是解压包内的 `translation` 绝对路径：

```powershell
python tools/check_translation_windows_cpu.py --repo . --expected-sha <固定候选SHA> --model-root <MODEL_ROOT> --output <新的证据目录>
```

该脚本实点 OCR → 全文卡选中 → 翻译 → 复制，用真实 OCR、真实服务、完整哈希校验和真实 CPU 推理处理一条合成句，无 mock、无 A/B 或评分。源码独立运行允许显式模型目录；runner 将源码 `translation-models` junction 指向随包目录，并加 `--require-default-discovery` 验证默认发现，未复制权重。脚本不替代 frozen EXE、物理 Windows 桌面、IME、DPI、Defender 或公司环境验收。结果在 `result.json` 中明确记录这些边界；smoke 失败不上传可试用包。

目标机另做最小补验：断网、完整解压，分别启动两个 EXE；无需导入即可翻译同一句，译文可复制，原文不变；移动整个目录后仍可用。首次慢于后续属于可能的加载行为，本轮不测性能或评分。删改模型应明确失败；关闭窗口可取消任务。保持旧 v0.2.4 设置/贴图兼容清单及 Excel/WPS/Teams/IME/DPI 原验收项。
