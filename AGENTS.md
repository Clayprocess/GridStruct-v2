# AGENTS.md — 给 Codex 的协作约定

## 硬约束

1. **视觉唯一真值源是 `styles/tokens.py`**。任何地方不许手写颜色十六进制，必须从 tokens 取。需要新颜色先加到 tokens 再用。
2. **动作图标唯一来源为 `assets/icons/` 内的 Google Material Symbols Rounded 静态 SVG**（`opsz=24, wght=400, FILL=0, GRAD=0`，专用长截图见资产 README）。Widgets 通过 `ui` 的 `tinted_icon`、`workbench_icon` 或 `paint_svg` 加载，QSS 共用 `styles` 的 `icon_source` 和 `tint_svg`。禁止内联 SVG、系统替代图标、emoji、附加图标库和运行时字体。增改资产同步 `tools/icon_manifest.json`。应用点阵标识、系统窗口按钮、网格辅助光标、色块和真实样式预览独立处理，位图预览用 `painted_icon`，颜色仍从 tokens 取。
3. **QSS 只许出现在 `styles/theme.py`**（由 tokens 生成）。业务代码里不许 `setStyleSheet`。
4. **模块边界见 README 表格**。跨模块默认调用各模块 `__init__.py` 暴露的接口；README 明确列出的公开子模块也可直接导入，当前 `ui.motion` 是共享动效公开接口。
5. 中文注释，英文标识符。Python 3.10+。

## 模块与数据完整性

- 按变化原因拆分模块。界面调用数据、算法、校验与导出，后者不依赖窗口，OCR 不反向依赖工作台。
- 新引擎通过现有识别结果与表格数据接口接入，业务流程不耦合具体模型。
- 运行 `python -X utf8 tools/check_architecture.py`。存量依赖只删不增，清理时同步收紧白名单。
- `tests/test_data_integrity_gate.py` 锁定以下红线，修复缺口时去掉对应严格 xfail。
  1. 长账号复制、导出为文本，保留每一位。
  2. 编号保留前导零。
  3. 负号和括号负数不得变正。
  4. 跨页列数或表头不一致不得静默拼接。
  5. 重识别、调框保留人工校正。
  6. 未完成的多页导出须明确区分。
  7. 复制和文件导出禁止执行识别出的公式文本。
  8. 导出保留合计与校验异常记录。
- 仓库只收合成样本，真实图片、PDF、答案放在仓库外，用 `tools/benchmark_tables.py --dataset-dir` 离线评测。

## 长截图模块映射与架构门禁

长截图由以下模块组成，跨模块默认通过 `capture/__init__.py` 的公开接口调用。

| 模块 | 职责 | 边界 |
| --- | --- | --- |
| `capture/longshot_match.py` | 零 Qt 的纯匹配算法 | 只依赖标准库、`numpy`、`cv2` |
| `capture/longshot_canvas.py` | O(1) 条带画布、历史索引和预览 | 可调用 `longshot_match`；算法依赖仍限于标准库、`numpy`、`cv2`；`QImage` 仅在 `render_preview` / `materialize` 边界导入 |
| `capture/longshot_platform.py` | Win32 复用 DIBSection 抓屏、静默留白光标停泊、注轮 | 平台边界和屏幕坐标换算，不承载拼接状态 |
| `capture/longshot_engine.py` | 5 状态单状态机（`IDLE`、`CAPTURING`、`PAUSED`、`TAIL_DRAG`、`FINISHING`）、采样调度和拼接提交 | `LongShotEngine._state` 是长截图唯一状态归属入口；不得依赖 `ui`、`styles` 或 `PySide6.QtWidgets` |
| `capture/longshot_ui.py` | 纯视图渲染器 | 不得依赖 `numpy`、`cv2`、`ctypes`、`longshot_match` 或 `longshot_canvas` |
| `capture/longshot.py` | 框选、浮窗生命周期和交付的薄门面 | 通过公开接口接入引擎与平台 |

`tools/check_architecture.py` 对上述门禁的实际规则只有三组：`longshot_engine.py` 禁止 `ui` / `styles` / `PySide6.QtWidgets`；`longshot_ui.py` 禁止 `numpy` / `cv2` / `ctypes` / `longshot_match` / `longshot_canvas`；`longshot_match.py` 只能依赖标准库、`numpy`、`cv2`，而 `longshot_canvas.py` 在此基础上允许依赖 `longshot_match`。平台模块和薄门面当前不在该脚本的专门禁依赖集合中。

## Qt Quick (QML)

- QML 统一放在根目录 `qml/`，通用控件放在 `qml/components/`。任何路径片段不得含 `translation`（便携包禁带离线包）。
- 业务模块通过 `from qml import GeminiView` 加载页面。由 `qml/bridge.py` 把 `styles/tokens.py` 的明暗配色、间距、圆角和字号注入上下文 `g`，QML 禁止硬编码颜色。图标只使用 `GeminiIcon`（`image://icons/<mode>/<role>/<key>`，由 Qt Quick 换算物理尺寸），动效用 `g.duration` 和 `Easing.OutCubic`，跟随 `ui.motion.motion_enabled()`。
- 使用 Qt Quick Controls Basic。禁止 WebEngine。新增 Qt 模块时同步检查 `tools/hooks/hook-PySide6.QtQml.py` 的打包白名单，两个入口共用同一份运行时。
- 设置窗口仍继承 `BaseDialog`，QML 只暂存编辑值，保存和回滚由 `SettingsDialog` 负责。离屏回归运行 `tools/check_qml_settings.py`、`tools/check_settings_save.py` 和 `tools/render_check.py`。

## Widgets UI 规范（shadcn 翻译版）

- 按钮分 5 种，用 dynamic property `class` 区分：`primary` / `secondary` / `outline` / `ghost` / `destructive`
  ```python
  btn.setProperty("class", "primary")
  ```
- 截图主工具条按钮用 `QToolButton` + `ghost` 样式，保留 18px 图标，其余常规工具统一 16px，hover 显示文字 tooltip。组切换小箭头用 `QToolButton#ToolCaret` 专用样式和 12px 图标；二级面板控件用各自的 QSS objectName 样式。
- 对话框继承 `ui/dialogs.py` 的 `BaseDialog`（统一样式、按钮排布）。
- 深色/浅色切换走 `styles/theme.py::apply_theme(app, mode)`，`mode` ∈ {"light", "dark", "system"}。

## 做事顺序

按 `../pixpin/pixpin-ui-spec.md` §9 的 P0→P2 阶段走。每阶段结束保证能跑、能点，再进下一阶段。

## 代码风格约束（必读）

写"刚好够用"的代码，禁止防御式编程：

1. **错误处理只在边界**：模块公开接口、文件 IO、网络请求处处理错误。
   内部函数不许 try/except 包裹，不许 `except Exception: pass`，
   不许写"以防万一"的空值检查——调用方保证前置条件。
2. **按改动验证**：优先运行对应的现有回归。明确要求单元测试时，将可独立运行的场景放在 `tests/`。
   跨窗口流程、明暗渲染和桌面验收沿用 `tools/` 的对应脚本。提交前自检见 [CONTRIBUTING.md](CONTRIBUTING.md)。
3. **禁止过度设计**：YAGNI。不许为"以后可能用"加的抽象层、钩子、插件机制、
   配置项。一个函数只做一件事，写完能删的就删。
4. **注释写"为什么"**：不许给显而易见的代码加注释，不许复述代码。
   注释只解释：非显而易见的决策、Qt 的坑、产品行为依据。
5. **违反以上任何一条，review 直接打回重写**，不逐行修。

## 验收标准

- 新窗口/对话框必须在明暗两套主题下离屏渲染截图自查（参考 `tools/render_check.py` 的写法）。
- 不引入新依赖先打招呼。PySide6 / onnxruntime 之外的新包要说明理由。

## 状态归属（改这些流程前先看）

各模块自己管自己的状态，不引入统一的状态机框架。下面这些状态只能经由列出的入口切换，不要另加布尔开关绕过：

| 状态 | 位置 | 唯一入口 |
| --- | --- | --- |
| 截图会话阶段 `Phase`（空闲/框选/标注/待开长截图/长截图） | `capture/flow.py` | `ScreenshotFlow` 内部赋值 `self._phase`；`start()` 只在 `IDLE` 时开始 |
| 结束一张截图前的确认 | `annotate/window.py` | `AnnotationWindow.confirm_discard()`：用户主动丢弃截图的入口（Esc、工具条关闭/取消、托盘退出、改做长截图）走它；有未保存标注或改过的识别文字才弹确认，设置里关掉“退出确认”则直接通过。程序内部直接 `close()` 不确认：复制、贴图、转表格、打开识别复核这类已把内容交出去的出口，以及 `ScreenshotFlow._cleanup()` / `cancel()` 收尾（托盘退出时已先确认过）。新增会丢内容的结束方式要先调用它，不要直接 `close()` |
| OCR 任务状态 `OCRState` | `ocr/controller.py` | `OCRController._set_state()` / `_enter_stage()`；界面用 `.waiting` / `.retryable`，不手写状态名清单。9 种状态的取值、`stateChanged(str)` 文本和工具条/贴图表现见 `tools/check_ocr_capture_card.py` 的 `STATE_CONTRACT` |
| 表格网格拖线预览 | `table/review.py` | `TableReview.set_grid(final=False)` 预览；被打断时由 `_settle()` 按松开提交 |
| 设置保存 | `settings/dialog.py` | `SettingsDialog._save()`：快捷键、开机自启、配置文件任何一步失败，都尽力把已生效的部分恢复到打开设置时（自启按注册表原值写回）。恢复本身也可能失败（例如原快捷键被别的程序占了），这时不会重试，只在“无法保存设置”的提示里写明哪一项没恢复、请用户重设 |

中途打断（按住鼠标时切工具、翻页、退出）和写入失败是最容易丢数据的地方：新增流程时先写能复现打断/失败的离屏脚本（`tools/check_*.py`）。
