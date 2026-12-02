# GC-MS 质谱工作台

导入 `technique: gcms` 且含 `ms_store` 的仪器数据后，创建图表会提供「打开质谱工作台」。也可点击左侧工具栏的 **MS**（提示文字「质谱工作台」）：选中 GC-MS 图表时直接打开，否则从已打开的画布标签页选择运行。重新加载页面后仍可从图表来源信息打开。

实现：`mcp/viewer_static/app/ms-workbench.js`、`styles/ms-workbench.css`。HR-MS 与在线质谱未纳入本轮；`MsWorkbench.panels.gcms = {eligible, open}` 保留按技术注册独立面板的扩展位置。

## 操作顺序

1. 概览显示文件、哈希、采集记录原文及单位、读取告警、扫描数、RT/质量范围和缓存质心状态。TIC 蓝线、BPC 棕线优先使用仪器导入路由返回的数据块，以保留桶内极值的最多 1200 点预览随图表来源保存，时间显式换算为分钟。分析和联动色谱从 `ms_store` 扫描缓存重建。没有块预览的旧来源或手动缓存验证入口会明确提示使用重建概览；若仪器单独存储 TIC 与扫描求和不一致，应查看采集信息中的读取器一致性记录。
2. 自动执行 `gcms/validate`，不运行峰检测；参数卡从返回的 `summary.parameters` 生成，全部可编辑，包括噪声窗口、峰顶/背景扫描数与质心确认。所有阈值均标明为**经验默认值**。改参后重新预检，最后点击「确认以上参数并检测峰」才以 `confirmed:true` 调用 `gcms/peaks`。
3. 峰表显示 RT、面积、面积 %、峰高、S/N、FWHM、拖尾与告警。按 `next_offset` 加载下一页，保持同一模板与参数。若引擎未提供全局面积 %，须加载完所有页后再归一化，避免用一页峰的面积充当全局分母。面积 % ≠ 质量分数或浓度，没有响应因子校正。
4. 色谱支持点击 RT、拖动范围内最高峰、滚轮缩放、Shift 拖动平移，以及直接输入 RT。峰表 RT 按钮选择引擎峰。`gcms/spectrum` 返回峰顶均值减侧翼背景的棒谱，最强 N 个 m/z 可调；准确前景/背景扫描下标逐一显示。橙色背景带按全程平均扫描间隔近似定位，不等间隔采集时以下标为准。
5. 「显示色谱」可切换 TIC/BPC/EIC，EIC 提供 m/z 列表与 Da/ppm 容差。多个离子窗口取并集。此处切换显示不会改动已确认的峰检测信号；要在 EIC 上检测须在参数卡改 `kind/ions`、预检并确认。
6. 导入 GCMSsolution `.xlsx/.xls/.csv/.txt` 峰表后，按文件名建议同名工作表。加载完整引擎峰表后，把每条参考行放到最近 RT 的引擎峰旁，显示 Name / 化学名、化学式、类别及 **ΔRT = 参考 RT − 引擎 RT**；多个参考行可指向同一个引擎峰。没有隐含 RT 容差，也不由邻近 RT 推断化学身份。引擎面积、峰高等数值原样保留。来源固定为「GCMSsolution NIST 检索结果（用户导出）」。
7. 用户以路径或文件上传加载 MSP/MassBank/JCAMP 谱库。上传转换为现有 `chem/library/load` 的 `text/format` 合约。选择引擎峰后，将 `gcms/spectrum.query_peaks` 原样传给 `chem/library/match`，显示候选、得分、状态、歧义和 ΔRI。可同时填写查询 RI 与容差；RI 柱型和温度程序须自行确认。截断的质谱不能进入检索。分数不代表鉴定概率。未实现可选的镜像谱图。

## 路由与集成

HTTP 均使用 `POST /api/ms/<route>`，解析 `{ok,result}`。已有 `gcms/validate/chromatogram/peaks/spectrum`、`chem/library/load/match` 保持原有请求形状；峰表按共用 contract 1 使用 `file_name/data_base64`，最大 50 MB。峰表路由缺失时显示明确的未集成提示，不伪造导入结果。

当前参考工作表还可通过 contract 4 的 `gcms/composition` 插入**单个运行**的类别面积组成，显式选择报告面积 %、计算面积 % 或原始面积，并填写数值条件和单位（不从文件名猜测条件）；保留工作簿、工作表、来源和口径。该功能等待 codex-4 路由集成；不做跨运行峰对齐或汇总表。

图表来源保留 `ms_store`、读取告警和导入块摘要；`App.commit` 的 `note` 保留分析 summaries。单个来源的元数据通过 `instrumentSourceInfo` 后的工作台 hook 附加，未修改导入/存储共享契约。

## 插图与分辨率

勾选色谱、质谱后一次插入，可同时加入两图，使用一次 `App.commit`（元素、画布尺寸、summary note 同一事务），一次撤销移除两图并恢复画布。原图和其他标签页不被改动。色谱标签来自峰表勾选，文字为 RT，不把谱库候选变成确认标签。

| 用途 | 优先模板 | 缺失时回退 |
| --- | --- | --- |
| 单运行色谱、多个运行 TIC 叠图 | `tpl-gcms-tic-overlay` | 单运行 `tpl-line`；多运行 `tpl-xrd-stack` |
| 峰质谱 | `tpl-ms-stick` | `tpl-line`，以同一质量的零值→强度→零值三点构成棒 |
| 当前运行类别组成 | `tpl-gcms-class-composition` | `tpl-bar-stacked` |

叠图从活动 `App.doc` 和 `/api/tabs`、`/api/tabs/doc?id=...` 搜集仍打开的 GC-MS 运行，按缓存哈希去重，可选择运行并编辑非重复标签。逐运行取原始 TIC，无平滑、无扣基线；各曲线显示归一化到 1，再垂直偏移，1.2 的间距为**经验显示默认值**。不执行 `gcms/series`，不做跨运行峰对齐。

分析曲线只接收 MS 路由抽稀预览与单个峰的汇总棒谱，概览沿用仪器导入路由的数据块并保存有限点预览；浏览器从不接收整批扫描的 `mz/intensity/offsets` 数组。工作台插图重新请求缓存路由并设 `max_points:10000`，检查色谱 `decimated:false`、质谱 `omitted_points:0` 后才写入完整数据。原始扫描缓存留在服务器，导出使用图表完整内联数组。

**当前限制：**现有后端将 `max_points` 限制为 10000；超过该上限的色谱/汇总谱会明确阻止插图，整批事务不会部分写入。不能把预览称为全分辨率导出。更大数据需要后续由后端提供完整导出路由。8100 扫描文件在此上限内，色谱插入为全部 8100 点。

## 验证与截图说明

从 `mcp` 目录运行：

```powershell
D:\anaconda3\python.exe -B -m unittest test_ms_workbench_ui -v
```

测试动态构造具有 3、6 min 两个已知高斯峰的 ANDI-CDF、合成 MSP 和两个工作表的 XLSX。覆盖真实导入向导、打开入口、改参后重新预检、显式确认、峰分页、选峰质谱、谱库候选、完整数据插入与一次撤销、刷新后再次打开、EIC、点击 RT、跨标签页 TIC 叠图及撤销。当前分支缺少峰表路由时，仅该测试以实际 HTTP 404 标记 skip，其余流程继续执行。

真实数据检查只读使用 lead 预解码缓存，将所需 `.npz` 复制到临时 `FIGURE_DATA_DIR/ms_cache/`，启动隔离 viewer，清除 `ELECTRON_RUN_AS_NODE`。仓库外的手动脚本通过 Playwright 临时注入缓存运行入口并调用现有公开 `App.commit/MsWorkbench.open`；该入口只存在于测试页面，不随产品发布。此检查不能替代 `.qgd` 读取器验证。

真实截图保存在用户指定的分析输出目录，**仓库不存放用户数据、衍生表或图片**：

- `HTL-300-oil-overview.png`：文件与缓存摘要、扫描与质量范围、TIC/BPC 总览、读取告警和参数卡。
- `HTL-300-oil-peak-spectrum.png`：选中峰的 RT 光标、背景带、带 m/z 标签的棒谱、扫描下标与引擎峰表。

科学定义与已有来源沿用 [GC-MS 引擎说明](gcms.md)、[GC-MS 参考依据](../references/ms/gcms.md)、[化学模块说明](chem.md)、[化学参考依据](../references/ms/chem.md)。UI 的预览上限 1200、最强标签默认 8（可设 0–50）、缩放步长、版面尺寸与叠图间距均为经验显示默认值，不是科学判据；未引入新科学常数。
