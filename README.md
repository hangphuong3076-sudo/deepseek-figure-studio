# DeepSeek Figure Studio：让科研图可修改、可追溯

**把数据、图形和修改记录放进同一个工作台，减少数据更新后重新排版的负担。** 项目面向需要反复修改论文图的研究生、科研人员和科研 Agent 开发者。以下描述对应 2026-11-12 本地候选版本，新增优化尚未发布到 GitHub。

[图文操作手册](docs/user-guide.md)

## 解决什么问题

科研绘图难在持续修改：更新数据后还要重调颜色和字号，拼图后发现标签太小，AI 改图又可能影响已确认内容。本项目希望让“从数据出图—局部修改—组合—导出”保留同一份可编辑工程，便于核对和返工。

## 怎样解决

CSV/Excel 导入后，用户先确认字段映射和统计含义，再创建图表。局部样式与数据绑定分开保存；AI 提交受约束的编辑操作，先显示前后预览，再由用户应用、撤销。数据来源、修改历史和导出文件可追溯。

工作台、DSH 插件与 MCP 共用 FigureDocument、EditOp 和 SVG 渲染核心，支持 SVG、PDF、PNG 等输出。项目重点是把可编辑性与可追溯性落实到交互流程中。

## 安装与运行

Windows 普通用户可解压 `DeepSeekFigureStudio-<版本>-win64-portable.zip` 后双击 `启动工作台.bat`；也可从源码目录运行联网安装器 `install.bat`。开发者可在 Python 3.13 + Node.js 22 环境中运行 `uv sync --locked --extra desktop`。详细步骤见 [INSTALL.md](INSTALL.md)。

独立运行时，AI 功能需要在工作台“设置”中配置 API Key；DSH 用户通过宿主桥接使用 AI，无需单独配置 key。

## 已验证的效果

本次审查抽查 **23 项测试，全部通过**，其中三组合成案例实际生成并解码了导出文件：

- 统计图更新为 12 行数据后保留系列颜色，并触发统计声明重审；89 mm、300 dpi 的 PNG 宽 1052 px。
- XPS 使用提供的拟合列，验证峰样式和反向轴；89 mm、600 dpi 的 PNG 宽 2103 px。
- 四面板只更新第 (d) 图，其余三图元素保持不变；183 mm、300 dpi 的 PNG 宽 2162 px。

这些结果证明对应流程可运行，**不能换算为画质或效率提升百分比**。[验证记录与限制](docs/review-2026-11-12/next-improvement-plan.md)

三组增益目前如实公开：

| 对照 | 已有结论 |
|---|---|
| 白板 Agent，不加载 SKILL | 尚无同条件实验，提升幅度待测 |
| 仅几句话的简单 Prompt | 尚无同条件实验，提升幅度待测 |
| GitHub 同领域优秀 SKILL | 已核查候选方案，尚无效果对照，提升幅度待测 |

同领域候选为 [Yuan1z0825 的 nature-figure](https://github.com/Yuan1z0825/nature-skills) 和 [K-Dense Inc. 的 scientific-visualization](https://github.com/K-Dense-AI/scientific-agent-skills)。高关注度不等于效果排名；它们已经重视数据真实性、多面板和交付检查。本项目拟重点验证交互编辑、数据更新与局部返工的成本优势，目前不宣称领先。

下一步将固定模型、工具权限、输入和预算，报告成功率、交付时间、修改正确率与盲评结果。现有其他 SKILL 的本地测评分数不计入本项目。

## 开发贡献与致谢

本项目的开发贡献是工作台、受控编辑操作、数据绑定展示覆盖及宿主接入的工程集成；不把通用科研绘图方法称为独创。

图件合同、多面板证据架构与 QA 方法参考 Yuan1z0825/nature-skills。配色来源包括 [Nan Xiao 的 ggsci](https://nanx.me/ggsci/)、[Brewer/Harrower 的 ColorBrewer](https://colorbrewer2.org/)、Okabe–Ito、Paul Tol、Matplotlib，以及 xuhangc、lcpmgh、Winn1y 的整理。感谢 DeepSeek Harness、svg2pdf-py、pypdfium2、Pillow 等项目维护者。[逐项来源及待核事项](docs/review-2026-11-12/next-improvement-plan.md#5-引用原创与资产出处)

当前仍需修复期刊检查误报和峰标注 ID 保留，补验干净环境安装、原生窗口及真实模型流程；共享坐标和共享图例尚未自动化。项目不恢复图片中的原始数据、不自动做 XPS 峰分解，也不保证期刊合规。项目代码采用 MIT 许可证；第三方依赖与资产来源见 `THIRD_PARTY_NOTICES.md`。
