# 复评要求核对

2026-12-28 在作者的 Windows 电脑上自测，不是平台评分。DeepSeek Harness 插件用[发布页](https://github.com/hangphuong3076-sudo/deepseek-figure-studio/releases/tag/v1.11.0)的 v1.11.0 安装包，玻尔插件用 1.16.3。

## 要求 1：全新安装零报错、激活全部工具、发布 v1.7+

| 要求 | 结果 |
|---|---|
| 标准打包方式全新安装 | 在全新的 DSH 目录里运行 `dsh plugin add`，退出码 0，1.4 秒完成。没有插件报错，只有一条 pnpm 的通用提示（对等依赖由 DSH 提供） |
| 激活全部工具 | DSH 启动后注册 36 个，与说明里的 36 个逐个对上 |
| 发布 v1.7+ | 已发布 v1.11.0 |
| 安装包自带的验收 `npm run test:pack` | 通过：Python 331 项；Node 114 项通过、1 项跳过 |

在 DSH 的安装目录深处直接运行 `npm run test:pack` 会因为 Windows 路径过长而失败，请先把安装包解压到较短的路径再运行。日常使用不受影响。

## 要求 2：两道题，240 秒内交齐三种格式

两张图都从安装好的插件里出，用插件自己的命令 `npm run figure`，计时包含启动。数据是仓库自带的合成示例。

| 题目 | DSH 插件 v1.11.0 | 玻尔插件 1.16.3 | 交付 |
|---|---:|---:|---|
| 双面板：HER 极化曲线 + `.txt` 拉曼光谱 | 1.9 秒 | 0.7 秒 | SVG、PDF、300 DPI PNG |
| 酶动力学，三次重复，误差棒 | 1.6 秒 | 0.7 秒 | SVG、PDF、300 DPI PNG |

DSH 插件的酶动力学用的是自带的「酶动力学 + DSF」双图，玻尔插件画的是单图。

**目视检查**：标号没有被裁切；HER 的电位和电流负号都在；文字没有压到曲线、数据点或边框。

![HER 极化曲线和拉曼光谱](images/review/her-raman.png)

![酶动力学和热稳定性](images/review/kinetics-dsf.png)

**与 Matplotlib 对照**：同一环境（Matplotlib 3.10.0），`npm run bench` 各跑 3 次，取中位数。每一方 3 次的图都相同。

| 题目 | 插件 | Matplotlib 脚本 |
|---|---:|---:|
| HER + 拉曼 | 1.33 秒 | 1.66 秒 |
| 酶动力学 + DSF | 1.25 秒 | 1.74 秒 |

## 新增：玻尔·科学空间插件

放在 [`bohrium/`](../bohrium/)，安装包见 [bohrium-v1.16.3](https://github.com/hangphuong3076-sudo/deepseek-figure-studio/releases/tag/bohrium-v1.16.3)。这一版主要修复长表画错的问题，详见[说明](../bohrium/README.md)。
