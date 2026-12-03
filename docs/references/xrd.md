# XRD 科学核对与常见缺陷参考

本文件供处理粉末 X 射线衍射（XRD）原始扫描、图稿自查修复与标准卡对照时核对公式与排错陷阱。所有物理常数（尤其是辐射波长 $\lambda$）优先采用仪器原始头或实验记录明确声明的数值，不得凭记忆覆盖或猜测。

## 1. 常见图稿缺陷分类（自查清单）

| 类别 | 常见缺陷 | 判定依据与修复原则 |
|---|---|---|
| 坐标与单位 | 横轴把 $\theta$ 标成 $2\theta$、漏写 `°`、误标 `Time (s)` 或错用弧度 | 核对源表列名、数值范围与仪器文件头；**仅当数据明确为 $\theta$ 时乘 2** |
| 曲线几何 | 曲线整体平移、截断、采样稀疏化、跨 `NaN`/精修排除区间误连线 | 用 SVG 刻度反演曲线坐标（`figure_xrd_analyze` `verify_svg`）与源数据逐点核对；发现几何错误须由源数据重绘 |
| 强度与背景 | 不同曝光时间直接对比 `counts`、背景扣除后静默截断负净值、先加 `offset` 再归一化 | 曝光不同时按 `counts / dwell_time_s` 统一为 `counts/s`；**默认保留负净值并告警**；严格先归一化再加纵向 `offset` |
| 图例与差谱 | 样品图例互换、差谱符号反写（如把 `Aged − Fresh` 画成 `Fresh − Aged`） | 用原始数据复算关键特征峰位与正负号，对照图上实际颜色与图例 |
| 参考棒与物相 | 漏标/错标 `(hkl)`、相对强度比例失真、峰标偏移真实 $2\theta$ 或压住峰顶 | 严格对照源峰表与 PDF/ICSD/COD 卡号；**峰位相近不足以单独定相**；避让标注须保留真实 $2\theta$ 锚点与引线 |
| 版式与导出 | 刻度朝外、多余背景网格线、文字转曲不可编辑、SVG 内嵌 `<image>` 位图、图例压线 | 默认闭合框 + 四边朝内主/次刻度且无网格线，保留可编辑 `<text>`，在目标 DPI 下复看导出位图 |

## 2. 常用 XRD 换算与定量分析公式

- **布拉格定律与跨波长换算**：
  - 布拉格方程：$2 d \sin\theta = n \lambda$（一级衍射 $n = 1$，$\theta = (2\theta)/2$）。
  - 散射矢量：$Q = \dfrac{4\pi \sin\theta}{\lambda}$（注意单位换算：$1\text{ \AA}^{-1} = 10\text{ nm}^{-1}$，$1\text{ nm} = 10\text{ \AA}$）。
  - 跨波长换算（$\lambda_1 \to \lambda_2$，如 $\text{Mo K}\alpha \leftrightarrow \text{Cu K}\alpha$ 或 $\text{Co K}\alpha \leftrightarrow \text{Cu K}\alpha$）：$\sin\theta_2 = (\lambda_2 / \lambda_1)\sin\theta_1$。若 $|\sin\theta_2| > 1$ 说明该反射在目标波长下物理不可观测，必须剔除或报错，不可截断。
- **零点漂移校准**：
  - 实测标准峰位 $2\theta_{\text{obs}}$ 与标准值 $2\theta_{\text{std}}$ 之差 $\Delta 2\theta_0 = 2\theta_{\text{obs}} - 2\theta_{\text{std}}$，校正后 $2\theta_{\text{corr}} = 2\theta_{\text{raw}} - \Delta 2\theta_0$。
- **空支架背景扣除**：
  - 仅在背景实测角度区间 $[\min(2\theta_{\text{bg}}), \max(2\theta_{\text{bg}})]$ 内线性插值，**禁止向区间外外推**（超界点置空断口并告警）；扣除后若出现负净计数率，默认原样保留并提示排查比例因子或统计涨落。
- **斜背景下的半高宽（FWHM）**：
  - 以峰两侧锚点连线作线性背景 $B(2\theta)$，净峰强 $I_{\text{net}}(2\theta) = I(2\theta) - B(2\theta)$；半高位于 $B(2\theta) + 0.5 \max(I_{\text{net}})$，在左右两翼分别线性插值求交点差，并明确区分实测总展宽与扣除仪器展宽后的物理展宽。
- **Williamson–Hall 晶粒尺寸与微应变**：
  - $\beta \cos\theta = \dfrac{K \lambda}{D} + 4 \varepsilon \sin\theta$（$\beta$ 与 $\theta$ 均须换算为**弧度**，仪器展宽扣除方式须注明线性或高斯平方差，回归线止于实测自变量区间）。
- **Rietveld 精修残差与可靠性因子**：
  - 残差 $y_{\text{diff}} = y_{\text{obs}} - y_{\text{calc}}$；在排除区间（excluded regions）必须断开曲线且不计入 $R_p$、$R_{wp}$：
  - $R_p = \dfrac{\sum |y_{\text{obs}} - y_{\text{calc}}|}{\sum |y_{\text{obs}}|}$，$R_{wp} = \sqrt{\dfrac{\sum w (y_{\text{obs}} - y_{\text{calc}})^2}{\sum w y_{\text{obs}}^2}}$。
- **Harris 织构系数**：
  - $\text{TC}(hkl) = \dfrac{I(hkl) / I_0(hkl)}{(1/N)\sum [I(h'k'l') / I_0(h'k'l')]}$，所选 $N$ 个反射的均值恒为 $1$。
- **内标法非晶/晶相绝对质量分数**：
  - 已知加入内标质量分数 $W_{\text{std}}$ 与精修晶相归一化比例 $w_{\text{std,calc}}$，各晶相绝对质量分数 $W_i = w_{i,\text{calc}} \times (W_{\text{std}} / w_{\text{std,calc}})$，非晶相 $W_{\text{amorphous}} = 1 - \sum W_{\text{crystalline}}$（需标明含内标原样基或扣除内标干基口径）。

## 3. 矢量与栅格核验陷阱

- **XML 往返与 `<use>` 引用**：原位修改或解析外部 SVG 时须保留 XML 命名空间与 `xlink:href` / `href` 目标 `id`，并对多 `<tspan>` 富文本显式使用 `tspan_index` 定位，防止静默丢失上下标或符号。
- **多子图独立标定与抗锯齿误判**：多面板 SVG 的曲线数值核验必须按各自 `axes_*` 或图表分组独立标定刻度，不可跨面板混用比例尺；栅格核查时勿把虚线留白误判为缺线，也勿把相交曲线抗锯齿混色误判为额外曲线。
