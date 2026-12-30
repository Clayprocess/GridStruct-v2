# 离线动作图标

此目录只收录 88 枚正式 SVG 和本说明。86 枚来自 [Google Material Symbols Rounded](https://github.com/google/material-design-icons)，字体轴固定为 `opsz=24, wght=400, FILL=0, GRAD=0`。按[官方码点](https://github.com/google/material-design-icons/tree/master/variablefont)提取轮廓，翻转 Y 轴，保留 960 × 960 网格，显示尺寸 24 × 24。轮廓有孔，使用 `fill="currentColor"`，不叠描边。来源字体 v392、摘要和转换记录见[声明](../../licenses/Material-Symbols.txt)及 [Apache 2.0](../../licenses/Apache-2.0.txt)。

`longshot.svg` 是 GridStruct 专用长截图图形。为区分下载与继续向下截图，在 24 × 24 坐标内使用上下断开的竖框和向下箭头，主干约 2 单位，同样用闭合轮廓填色。

`github.svg` 是链接到 GitHub 项目和政策的品牌标识，沿用 [GitHub Mark](https://github.githubassets.com/images/modules/logos_page/github-mark.zip) 单色轮廓，使用 98 × 98 画布和 `currentColor`。

## 使用与更新

- Widgets 从 `ui` 导入 `tinted_icon`、`workbench_icon` 或 `paint_svg`，QML 只用 `GeminiIcon`。QSS 经 `styles/theme.py` 生成染色缓存。主题颜色取自 `styles/tokens.py`。
- 常规图标 16，截图主条 18，分组箭头 12。保留动作 ID。文字模式用 `mode-text`，标注用 `type`，表格入口、页签和方案共用 `table`。收起用 `collapse`，录制用 `record`，椭圆用 `circle`，长截图方向用 `arrow-down` 和 `arrow-right`，继续用 `play`，暂停用 `pause`，停止用 `stop`，矩形用 `square`。
- 打开新文件用 `folder-open`，打开识别工作台用 `open-wb`，文件另存用 `save-as`，保存设置用 `save`，导出用 `export`，下载用 `download`。合并、取消合并和跨页接续分别用 `table-cells-merge`、`table-cells-split`、`combine`，旋转用 `rotate-cw` 和 `rotate-ccw`。
- 更新时同步 [构建校验清单](../../tools/icon_manifest.json) 的字形、码点和 SVG 字节 SHA-256。运行时只读取本目录 SVG，无字体或联网依赖。禁止在此添加子目录、字体、预览或旧库。应用点阵标识单独放在 `assets/app/`。
