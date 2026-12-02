# QGD 测试数据来源与限制

仓库不包含用户 QGD、预解码缓存、峰表工作簿或其派生数据。

`mcp/test_ms_qgd.py::build_cfb` 为按 Microsoft MS-CFB §2.2–2.7 独立编写的最小测试 writer，在运行时创建 v3/v4 容器、mini-stream、多扇区及外置 DIFAT；`qgd_streams` 为三次扫描的人工已知值，其中包括超过 uint16 的 24 位强度。没有从真实 QGD 复制二进制片段。

`mcp/test_ms_peak_tables.py` 用 openpyxl 构建人工工作簿；少量 BIFF8 记录构成额外 xls 测试。合成条目不是化合物鉴定结果。

真实文件测试仅在任务指定的外置私有数据目录存在时运行，缺少时跳过。公开容器规范、报表字段依据和未验证的 ASCII 格式说明见 [QGD 引用](../../../docs/references/ms/qgd.md)，使用边界见 [读取文档](../../../docs/ms/qgd.md)。
