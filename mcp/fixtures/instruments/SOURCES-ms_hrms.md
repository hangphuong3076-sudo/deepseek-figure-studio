# HRMS 公开测试样例

取得日期：2026-12-02；源仓库 [levitsky/pyteomics](https://github.com/levitsky/pyteomics)。已检查仓库 README 的 Apache 标识、根 LICENSE（Apache-2.0）及 NOTICE；数据文件未见单独覆盖许可声明。保留 `LICENSE-ms_hrms-pyteomics.txt` 与 `NOTICE-ms_hrms-pyteomics.txt`。这里只使用数据，不复制其代码。

| 本地文件 | 原始链接 | 字节 | 用途/限制 |
| --- | --- | ---: | --- |
| hrms_pyteomics_test.mzML | https://raw.githubusercontent.com/levitsky/pyteomics/master/tests/test.mzML | 445302 | 两次真实 profile 扫描，19914点/扫描；混合32/64位与zlib/无压缩；version为空、声明1.1 schema；reader 明确告警后按声明读取 |
| hrms_pyteomics_test.mzXML | https://raw.githubusercontent.com/levitsky/pyteomics/master/tests/test.mzXML | 16711 | 原始是2.0，保持原文件不改；reader拒绝2.x；测试在内存中仅将命名空间改为3.2以验证真实网络端序数组，不当作原生3.x验证 |
| hrms_pyteomics_test.mgf | https://raw.githubusercontent.com/levitsky/pyteomics/master/tests/test.mgf | 504 | 两扫描，各6峰，TITLE/前体/电荷/RT；文件标明根据 Matrix Science 格式示例制作 |

原文件不作内容修改；新增文件名前缀避免和其他 worker 撞名。另有确定性合成 mzML/mzXML/MGF/CSV 数据由 test_ms_hrms.py 在内存构造，不含用户数据。

下载文件 SHA-256（用于固定 master URL 对应的实际字节）：

```text
0875f22ba358d4b3224c5a9c96d427c8d5ae9e68c50dd830c533819ab76bde7a  hrms_pyteomics_test.mzML
4748f503d8f441300f60f0472aed19810d2f4a45567178353ca56d769e54779d  hrms_pyteomics_test.mzXML
129c88cdc29da7fcf5dd582b6a33e87e3705a0d3d49b41fdf180765421877ebd  hrms_pyteomics_test.mgf
```
