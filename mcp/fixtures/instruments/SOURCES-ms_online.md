# 在线 MS 公开夹具

来源核验日期：2026-12-02。全部来自 CyanoTools 上游仓库自带示例；无用户数据。

| 文件 | 上游 URL | 许可 | 下载大小 | SHA-256 |
|---|---|---|---|---|
| `hiden_massoft7_public.csv` | [Example file MassSoft 7.csv](https://raw.githubusercontent.com/Zastupic/cyano-tools/main/website/static/files/examples/mims/Example%20file%20MassSoft%207.csv) | MIT | 339044 bytes | `381638a9cb1f284dae40bc9adbbcf8cfc813728e32cbefda9b9034473f7783b9` |
| `quadera_public.asc`，仅主仓库 git-ignored `docs/optimization/instruments/fixtures/` | [Example file Quadera.asc](https://raw.githubusercontent.com/Zastupic/cyano-tools/main/website/static/files/examples/mims/Example%20file%20Quadera.asc) | MIT | 1322047 bytes | `526311fe27a1082a3e150a9721e602ea7bd987181170e5fd8bede599eed863e6` |

许可依据：[上游 LICENSE](https://raw.githubusercontent.com/Zastupic/cyano-tools/main/LICENSE)，
MIT 覆盖仓库及其附带文档/示例，无样本目录单独限制；完整版权和许可声明保存在 [LICENSE-ms_online.txt](LICENSE-ms_online.txt)。
未从上游复制解析器或其他代码。
[CyanoTools MIMS 页面](https://www.cyano.tools/MIMS)明确提供这两个仪器示例的演示入口。
网站 ZIP 内版本与 GitHub 文件换行字节不同，因此测试和上述哈希统一使用 **GitHub 原文件**。

大样本测试默认检查：
`E:/绘图框架/plugins/deepseek-figure-bundle/docs/optimization/instruments/fixtures/quadera_public.asc`。
可用 `ONLINE_MS_QUADERA_FIXTURE` 指定下载位置；缺失时明确 skip。
Hiden 样本是带固定 m/z 扫描设置的真实 MID，未导出离子流单位；测试验证不会暗中填单位或从气体名猜质量。
QUADERA 样本是独立时间三列组 MID，测试验证保留不同通道时间、尾部长度差异，显式公共网格才进行插值。

没有找到可核实许可的 PV MassSpec、MKS、Inficon 或 SRS RGA 文本样本，这些布局不标记为真实文件已验证。
