import base64
import hashlib
import io
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZIP_DEFLATED

import openpyxl

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE/"py"))
import ms
from ms import peak_tables as tables

REAL_ROOT = Path("F:/2026-11/GCMS数据")


def workbook_bytes():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "合成运行"
    ws.append(["合成峰表"])
    ws.append(["序号","保留时间","峰面积","峰面积%","峰高","峰高%","化学式","结构式","Name","化学名","分子量",None,"类别","CAS","SI","备注","备注"])
    ws.append([1,1.5,100,12.0,30,10,"C12H12N202S",None,"candidate","候选",248,"空列值","含氮","1-2-3",80,"左","右"])
    ws.append([2,2.5,300,None,90,None,"C7H9N0",None,None,None,123,None,None])
    ws.append([3,3.5,None,None,None,None,"CH4O",None,"Methanol",None,32.04,None,None])
    ws.append(["总计",None,400,100])
    ws.merge_cells("P1:Q1")
    summary = wb.create_sheet("汇总")
    summary.append(["序号","260℃保留时间","280℃保留时间","峰面积"])
    summary.append([1,1.2,1.3,200])
    wb.create_sheet("说明").append(["备注","无峰表"])
    section = wb.create_sheet("混合分节")
    section.append(["Ret.Time","Area","Height"])
    section.append([1.5,100,40])
    section.append(["[Spectrum Process Table]"])
    section.append(["# of Spectrum",89])
    section.append([2,10,20])
    stream = io.BytesIO()
    wb.save(stream)
    wb.close()
    return stream.getvalue()


def simple_xlsx(two_sheets=False):
    wb = openpyxl.Workbook()
    wb.active.title = "Run A"
    if two_sheets:
        wb.create_sheet("Run B")
    for ws in wb:
        ws.append(["RT", "Area"])
        ws.append([1, 10])
    stream = io.BytesIO()
    wb.save(stream)
    wb.close()
    return stream.getvalue()


def rewrite_xlsx(raw, replacements):
    output = io.BytesIO()
    with ZipFile(io.BytesIO(raw)) as source, ZipFile(output, "w", ZIP_DEFLATED) as target:
        for name in source.namelist():
            value = replacements.get(name, source.read(name))
            if value is not None:
                target.writestr(name, value)
    return output.getvalue()


class PeakTableTests(unittest.TestCase):
    def test_duplicate_diagnostics_are_bounded_and_count_all_pairs(self):
        # Audit F01: 12 KB must not materialize 4,498,500 pair objects/warnings.
        count = 3000
        result = tables.import_table(b"RT,Area\n" + b"1,1\n" * count, "duplicates.csv")
        run = result["runs"][0]
        self.assertEqual([p["row"] for p in run["peaks"]], list(range(2, count + 2)))
        self.assertTrue(all(p["area"] == 1 for p in run["peaks"]))
        total = count * (count - 1) // 2
        diagnostics = run["duplicate_diagnostics"]
        self.assertEqual(diagnostics, {"total_pairs": total, "detailed_pairs": 100,
                                      "omitted_pairs": total - 100, "truncated": True, "detail_limit": 100})
        self.assertEqual(len(run["possible_duplicates"]), 100)
        self.assertEqual(len(run["warnings"]), 101)
        self.assertIn("共 4498500 对", run["warnings"][-1])
        self.assertIn("省略 4498400 对", run["warnings"][-1])
        self.assertEqual(result["summary"]["counts"]["possible_duplicate_pairs"], total)
        self.assertEqual(result["summary"]["counts"]["possible_duplicate_pairs_omitted"], total - 100)

    def test_duplicate_sweep_matches_independent_pair_count_on_unsorted_rt(self):
        import random
        times = [0, .002, .0040000000005, .006000000002, .02, .02, .0205, .021, .022]
        random.Random(42).shuffle(times)
        text = "RT,Area\n" + "\n".join("%.15g,%d" % (rt, i) for i, rt in enumerate(times))
        run = tables.import_table(text.encode(), "windows.csv")["runs"][0]
        expected = {(i+2, j+2) for i, a in enumerate(times) for j, b in enumerate(times)
                    if i < j and abs(a-b) <= .002 + 1e-12}
        self.assertEqual({(p["row_a"], p["row_b"]) for p in run["possible_duplicates"]}, expected)
        self.assertEqual(run["duplicate_diagnostics"]["total_pairs"], len(expected))
        self.assertFalse(run["duplicate_diagnostics"]["truncated"])
        # A non-clique window exceeding the detail cap still counts every neighbour.
        times = [.001 * i for i in range(200)]
        text = "RT,Area\n" + "\n".join("%.6f,1" % rt for rt in reversed(times))
        run = tables.import_table(text.encode(), "many-windows.csv")["runs"][0]
        self.assertEqual(run["duplicate_diagnostics"]["total_pairs"], 199 + 198)
        self.assertEqual(len(run["possible_duplicates"]), 100)

    def test_nullable_duplicate_areas_keep_nulls_and_use_chinese_warning(self):
        for raw, expected in ((b"RT,Area\n1,\n1.001,2\n", [None, 2]),
                              (b"RT,Name\n1,A\n1.001,B\n", [None, None])):
            with self.subTest(raw=raw):
                run = tables.import_table(raw, "nullable.csv")["runs"][0]
                self.assertEqual([p["area"] for p in run["peaks"]], expected)
                pair = run["possible_duplicates"][0]
                self.assertEqual([pair["area_a"], pair["area_b"]], expected)
                self.assertIn("area=未提供", run["warnings"][0])
                self.assertIsNone(run["peaks"][0]["area_pct_computed"])

    def test_strict_csv_errors_include_physical_line_and_record_start(self):
        for text, line, start in (
                ('RT,Area,Name\n1,2,"abc\n2,3,def\n', 3, 2),
                ('RT,Area,Name\n1,2,"abc"x\n', 2, 2),
                ('RT,Area,Name\r\n1,2,"valid\r\nname"\r\n2,3,"unclosed', 4, 4),
                ('RT,Retention Time\n1,2\n3,"unclosed', 3, 3)):
            with self.subTest(text=text), self.assertRaisesRegex(
                    ValueError, "CSV 第 %d 行格式错误（记录起始于第 %d 行）" % (line, start)):
                tables.import_table(text.encode(), "bad.csv")
        text = 'RT,Area,Name\r\n1,2,"first\r\nsecond, ""quoted"""\r\n2,3,plain\r\n'
        run = tables.import_table(text.encode(), "good.csv")["runs"][0]
        self.assertEqual([p["name"] for p in run["peaks"]], ['first\r\nsecond, "quoted"', 'plain'])
        self.assertEqual([p["area"] for p in run["peaks"]], [2, 3])
        with self.assertRaisesRegex(ValueError, "CSV 第 1 行格式错误"):
            tables.import_table(b'x' * (tables.csv.field_size_limit() + 1) + b'\nRT,Area\n1,2', "preamble.csv")

    def test_xlsx_missing_declared_payload_or_relationship_is_rejected(self):
        raw = simple_xlsx(two_sheets=True)
        with ZipFile(io.BytesIO(raw)) as archive:
            rels = archive.read("xl/_rels/workbook.xml.rels")
            workbook = archive.read("xl/workbook.xml")
        import re
        mutations = [
            {"xl/worksheets/sheet2.xml": None},
            {"xl/_rels/workbook.xml.rels": re.sub(rb'<Relationship\b[^>]*Id="rId2"[^>]*/>', b"", rels)},
            {"xl/workbook.xml": workbook.replace(b'r:id="rId2"', b'r:id="rId9"')},
            {"xl/_rels/workbook.xml.rels": rels.replace(b'/xl/worksheets/sheet2.xml', b'/xl/worksheets/sheet1.xml')},
            {"xl/worksheets/sheet2.xml": b'<invalid/>'},
            {"xl/worksheets/sheet2.xml": b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"/>'},
        ]
        for mutation in mutations:
            with self.subTest(parts=list(mutation)), self.assertRaisesRegex(ValueError, "工作表 Run B.*结构损坏"):
                tables.import_table(rewrite_xlsx(raw, mutation), "partial.xlsx")
        with self.assertRaisesRegex(ValueError, "工作表 Run A.*结构损坏"):
            tables.import_table(rewrite_xlsx(simple_xlsx(), {"xl/worksheets/sheet1.xml": None}), "missing.xlsx")
        with self.assertRaisesRegex(ValueError, "关系类型无效"):
            tables.import_table(rewrite_xlsx(raw, {"xl/_rels/workbook.xml.rels": rels.replace(
                b'/worksheet"', b'/invalid"')}), "bad-type.xlsx")
        # Non-peak sheets are legitimate skips, covered with multi-RT and notes sheets.
        valid = tables.import_table(workbook_bytes(), "valid.xlsx")
        self.assertEqual([s["sheet"] for s in valid["skipped_sheets"]], ["汇总", "说明"])

    def test_xlsx_bounds_and_work_budget_reject_before_cell_iteration(self):
        raw = simple_xlsx()
        with ZipFile(io.BytesIO(raw)) as archive:
            xml = archive.read("xl/worksheets/sheet1.xml")
        mutations = [
            (xml.replace(b'A1:B2', b'A1:B2147483647').replace(b'r="2"', b'r="2147483647"')
                .replace(b'A2', b'A2147483647').replace(b'B2', b'B2147483647'), "行列范围无效"),
            (xml.replace(b'A1:B2', b'A1:B1048576'), "行×列工作量超限"),
            (xml.replace(b'A1:B2', b'A1:XFE2'), "行列范围无效"),
            (xml.replace(b'<dimension ref="A1:B2"/>', b'').replace(b'r="2"', b'r="2147483647"'), "行列范围无效"),
            (xml.replace(b'A1:B2', b'A1:A1'), "声明范围未覆盖"),
        ]
        for value, message in mutations:
            with self.subTest(message=message), patch(
                    'openpyxl.worksheet._read_only.ReadOnlyWorksheet.iter_rows', side_effect=AssertionError("must reject before iter_rows")):
                with self.assertRaisesRegex(ValueError, message):
                    tables.import_table(rewrite_xlsx(raw, {"xl/worksheets/sheet1.xml": value}), "bounds.xlsx")
        # The work budget is inclusive, and an ordinary sparse rectangle remains valid.
        with patch.object(tables, "MAX_WORKSHEET_CELLS", 4):
            self.assertEqual(len(tables.import_table(raw, "boundary.xlsx")["runs"][0]["peaks"]), 1)
        with patch.object(tables, "MAX_WORKSHEET_CELLS", 3), self.assertRaisesRegex(ValueError, "工作量超限"):
            tables.import_table(raw, "over.xlsx")

    def test_xlsx_uncompressed_worksheet_size_checked_before_open(self):
        raw = simple_xlsx()
        original_open = ZipFile.open
        opened = []

        def checked_open(archive, name, *args, **kwargs):
            opened.append(name)
            return original_open(archive, name, *args, **kwargs)

        with patch.object(tables, "MAX_WORKSHEET_BYTES", 100), patch.object(ZipFile, "open", checked_open):
            with self.assertRaisesRegex(ValueError, "解压后大小超过"):
                tables.import_table(raw, "large-xml.xlsx")
        self.assertNotIn("xl/worksheets/sheet1.xml", opened)

    def test_similarity_headers_raw_scores_and_scales(self):
        for header in ("SI", "Similarity", "相似度", "相似度(%)", "Sim.", "Match", "Similarity Index"):
            with self.subTest(header=header):
                run = tables.import_table(("R.Time,Area,%s\n1,100,85\n2,50,\n" % header).encode(), "si.csv")["runs"][0]
                self.assertEqual(run["similarity_column"], header)
                self.assertEqual(run["peaks"][0]["similarity"], 85)
                self.assertIsNone(run["peaks"][1]["similarity"])
                self.assertEqual(run["similarity_scale"], "0-100")
                self.assertEqual(run["similarity_scale_ambiguous"], "%" not in header)
        for header, score, scale, ambiguous in (
                ("SI", ".85", "0-1", True), ("SI", "850", "0-999", False),
                ("SI (0-1)", ".85", "0-1", False), ("SI (0-999)", "85", "0-999", False),
                ("SI (0-100)", "1", "0-100", False), ("SI", ".85%", "0-100", False)):
            with self.subTest(header=header, score=score):
                run = tables.import_table(("R.Time,Area,%s\n1,10,%s\n" % (header, score)).encode(), "si.csv")["runs"][0]
                self.assertEqual(run["similarity_scale"], scale)
                self.assertEqual(run["similarity_scale_ambiguous"], ambiguous)
                self.assertEqual(any("有歧义" in w for w in run["warnings"]), ambiguous)

    def test_similarity_invalid_and_missing_column_are_not_passes(self):
        run = tables.import_table(b"R.Time,Area,SI (0-100)\n1,10,120\n2,10,-1\n3,10,NaN\n", "bad.csv")["runs"][0]
        self.assertTrue(all(p["similarity"] is None for p in run["peaks"]))
        self.assertEqual(run["peaks"][0]["extra"]["SI (0-100)"], 120)
        run = tables.import_table(b"R.Time,Area\n1,10\n", "no.csv")["runs"][0]
        self.assertIsNone(run["similarity_column"])
        self.assertIsNone(run["peaks"][0]["similarity"])

    def test_long_form_hit_rank_does_not_duplicate_peak_area(self):
        text = "R.Time,Area,Hit #,CompName,SI\n1,100,Hit 1,first,90\n1,100,2,second,85\n2,50,1,third,80\n"
        run = tables.import_table(text.encode(), "hits.csv")["runs"][0]
        self.assertEqual([p["name"] for p in run["peaks"]], ["first", "third"])
        self.assertAlmostEqual(run["peaks"][0]["area_pct_computed"], 100 / 150 * 100)
        self.assertTrue(any("Hit #" in w for w in run["warnings"]))

    def test_merged_header_cells_keep_values_in_extra(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["Ret.Time","Area","合并备注",None,"Formula"])
        ws.merge_cells("C1:D1")
        ws.append([1.25,100,"左","右","[13C]"])
        raw = io.BytesIO()
        wb.save(raw)
        wb.close()
        run = tables.import_table(raw.getvalue(),"merged.xlsx")["runs"][0]
        self.assertEqual(run["peaks"][0]["extra"],{"合并备注":"左","column_4":"右"})
        self.assertEqual(run["peaks"][0]["formula"],"[13C]")
        self.assertFalse(run["warnings"])

    def test_near_duplicate_rt_rows_are_preserved_and_reported(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "重叠积分"
        ws.append(["Ret.Time", "Area", "Area%", "Name"])
        ws.append([22.990, 1119, 11.19, "n-Hexadecanoic acid"])
        ws.append([22.991, 1032, 10.32, "n-Hexadecanoic acid"])
        ws.append([23.100, 50, 0.5, None])
        raw = io.BytesIO()
        wb.save(raw)
        wb.close()
        run = tables.import_table(raw.getvalue(), "duplicates.xlsx")["runs"][0]
        self.assertEqual(len(run["peaks"]), 3)
        self.assertEqual([p["area_pct"] for p in run["peaks"]], [11.19, 10.32, 0.5])
        self.assertEqual(len(run["possible_duplicates"]), 1)
        pair = run["possible_duplicates"][0]
        self.assertEqual((pair["row_a"], pair["row_b"]), (2, 3))
        self.assertEqual((pair["rt_min_a"], pair["rt_min_b"]), (22.99, 22.991))
        self.assertEqual((pair["area_a"], pair["area_b"]), (1119, 1032))
        self.assertAlmostEqual(pair["area_pct_computed_a"], 1119 / 2201 * 100)
        self.assertAlmostEqual(pair["area_pct_computed_b"], 1032 / 2201 * 100)
        warning = " ".join(run["warnings"])
        self.assertIn("第 2 行", warning)
        self.assertIn("第 3 行", warning)
        self.assertIn("11.19", warning)
        self.assertIn("10.32", warning)
        self.assertIn("经验默认值", warning)

    def test_xls_biff_workbook_via_xlrd(self):
        # Independent BIFF8 records: MS-XLS BOF, BoundSheet8, Label, Number.
        from test_ms_qgd import build_cfb
        def record(code, data=b""):
            return struct.pack("<HH",code,len(data))+data
        def bof(kind):
            return record(0x0809,struct.pack("<4H2I",0x600,kind,0x2013,1997,1,6))
        def label(row,col,text):
            return record(0x0204,struct.pack("<4HB",row,col,0,len(text),0)+text.encode("ascii"))
        sheet = bof(0x10)+record(0x0081,struct.pack("<H",0))
        sheet += record(0x0200,struct.pack("<IIHHH",0,2,0,3,0))
        sheet += label(0,0,"Ret.Time")+label(0,1,"Area")+label(0,2,"Name")
        for col,value in ((0,1.5),(1,1234.)):
            sheet += record(0x0203,struct.pack("<3Hd",1,col,0,value))
        sheet += label(1,2,"candidate")+record(0x000A)
        bound = lambda offset: record(0x0085,struct.pack("<IBBBB",offset,0,0,3,0)+b"Run")
        globals_size = len(bof(5)+bound(0)+record(0x000A))
        workbook = bof(5)+bound(globals_size)+record(0x000A)+sheet
        result = tables.import_table(build_cfb({"Workbook":workbook}),"test.xls")
        run = result["runs"][0]
        self.assertEqual(run["sheet"],"Run")
        self.assertEqual(run["peaks"][0]["rt_min"],1.5)
        self.assertEqual(run["peaks"][0]["area"],1234.)
        self.assertEqual(run["peaks"][0]["name"],"candidate")

    def test_contract_header_names_blanks_extras_formulas_and_summary(self):
        raw = workbook_bytes()
        result = ms.dispatch("gcms/peak-table/import",{
            "file_name":"known.xlsx","data_base64":base64.b64encode(raw).decode()}, {})
        self.assertEqual(result["workbook"],{"file_name":"known.xlsx","sha256":hashlib.sha256(raw).hexdigest()})
        self.assertEqual([r["sheet"] for r in result["runs"]],["合成运行","混合分节"])
        run = result["runs"][0]
        self.assertEqual(run["columns"]["rt_min"],"保留时间")
        self.assertEqual(run["columns"]["category"],"类别")
        self.assertEqual(len(run["peaks"]),3)
        p,q,r = run["peaks"]
        self.assertEqual(p["row"],3)
        self.assertEqual(p["formula"],"C12H12N202S")
        self.assertEqual(p["area_pct"],12.)
        self.assertEqual(p["area_pct_computed"],25.)
        self.assertEqual(q["area_pct_computed"],75.)
        self.assertIsNone(q["area_pct"])
        self.assertIsNone(r["area_pct_computed"])
        self.assertEqual(p["extra"],{"序号":1,"column_12":"空列值","备注":"左","备注@17":"右"})
        self.assertEqual(p["cas"],"1-2-3")
        self.assertEqual(p["si"],80)
        self.assertIsNone(r["height_pct"])
        self.assertTrue(any("C12H12N202S" in w and "不一致" in w for w in run["warnings"]))
        self.assertTrue(any("C7H9N0" in w and "无法解析" in w for w in run["warnings"]))
        self.assertEqual(len(result["skipped_sheets"]),2)
        self.assertIn("2 个保留时间列",result["skipped_sheets"][0]["reason"])
        self.assertIn("未检测到",result["skipped_sheets"][1]["reason"])
        self.assertEqual(len(result["runs"][1]["peaks"]),1)
        self.assertIn("其他分节",result["runs"][1]["warnings"][0])
        self.assertEqual(result["summary"]["source_label"],"GCMSsolution NIST 检索结果（用户导出）")
        self.assertIn("不等于质量",result["summary"]["area_pct_note"])
        json.dumps(result,allow_nan=False,ensure_ascii=False)

    def test_local_path_and_uploaded_bytes_agree(self):
        raw = workbook_bytes()
        with tempfile.TemporaryDirectory(prefix="gcms-peak-tables-") as folder:
            path = Path(folder)/"test.xlsx"
            path.write_bytes(raw)
            local = tables.import_request({"path":str(path)})
            upload = tables.import_request({"file_name":path.name,"data_base64":base64.b64encode(raw).decode()})
            for key in ("workbook","runs","skipped_sheets"):
                self.assertEqual(local[key],upload[key])

    def test_real_english_export_headers_and_delimiters(self):
        text = 'Peak#\tRet.Time\tArea\tArea%\tHeight\tHeight%\tName\tFormula\tCAS\tSI\tMolWeight\tMark\n1\t1.25\t120\t70\t10\t40\t"candidate, one"\tC2H6O\t64-17-5\t95\t46\tV\n'
        p = tables.import_table(text.encode(),"en.txt")["runs"][0]["peaks"][0]
        self.assertEqual(p["rt_min"],1.25)
        self.assertEqual(p["name"],"candidate, one")
        self.assertEqual(p["mw"],46)
        self.assertEqual(p["extra"]["Mark"],"V")
        for delimiter in (",",";","\t"):
            with self.subTest(delimiter=delimiter):
                text = delimiter.join(["R.Time","Area","Height"])+"\n"+delimiter.join(["1.25","100","10"])
                run = tables.import_table(text.encode(),"table.csv")["runs"][0]
                self.assertEqual(run["peaks"][0]["area_pct_computed"],100)

    def test_chinese_encoding_and_null_optional_fields(self):
        text = "保留时间\t峰面积\t化学式\n1.2\t0\tC2H6O\n1.3\t0\tCH4\n"
        for encoding in ("utf-8-sig","gbk","utf-16"):
            with self.subTest(encoding=encoding):
                run = tables.import_table(text.encode(encoding),"中文.txt")["runs"][0]
                p = run["peaks"][0]
                self.assertIsNone(p["area_pct"])
                self.assertIsNone(p["area_pct_computed"])
                self.assertIsNone(p["height"])
                self.assertIsNone(p["mw"])
                self.assertFalse(run["warnings"])

    def test_invalid_numbers_and_duplicate_optional_columns(self):
        text = 'Ret.Time,Area,Area,Height,MW\n1.2,NaN,12,-2,inf\ninvalid,2,3,4,5\n'
        run = tables.import_table(text.encode(),"invalid.csv")["runs"][0]
        self.assertEqual(len(run["peaks"]),1)
        p = run["peaks"][0]
        self.assertIsNone(p["area"])
        self.assertIsNone(p["height"])
        self.assertIsNone(p["mw"])
        self.assertEqual(p["extra"]["Area"],"NaN")
        self.assertEqual(p["extra"]["Area@3"],"12")
        self.assertTrue(any("保留时间缺失" in w for w in run["warnings"]))

    def test_request_validation_and_size_cap(self):
        for body in ({},{"file_name":"x.csv","data_base64":"?"},{"path":"missing","file_name":"x"},
                     {"file_name":3,"data_base64":""}, {"path":3}):
            with self.subTest(body=body), self.assertRaises(ValueError):
                tables.import_request(body)
        with patch.object(tables,"MAX_BYTES",4):
            with self.assertRaisesRegex(ValueError,"50 MiB"):
                tables.import_request({"file_name":"x.csv","data_base64":base64.b64encode(b"123456789").decode()})
            with self.assertRaisesRegex(ValueError,"50 MiB"):
                tables.import_table(b"12345","x.csv")
        with self.assertRaisesRegex(ValueError,"无法读取"):
            tables.import_request({"path":"Z:/nonexistent-qgd-test.csv"})
        with self.assertRaisesRegex(ValueError,"解析失败"):
            tables.import_table(b"not excel","x.xlsx")
        with self.assertRaisesRegex(ValueError,"仅支持"):
            tables.import_table(b"some bytes","x.exe")

    def test_unverified_ascii_sections_and_unknown_rt_units_rejected(self):
        for section in ("[MC Peak Table]","[Peak Table]"):
            with self.assertRaisesRegex(ValueError,"布局未验证"):
                tables.import_table((section+"\nRet.Time\tArea\n1\t10").encode(),"vendor.txt")
        run = tables.import_table(b"Ret.Time (s),Area\n1.2,100","seconds.csv")
        self.assertFalse(run["runs"])
        self.assertIn("未知单位",run["skipped_sheets"][0]["reason"])


@unittest.skipUnless(REAL_ROOT.is_dir(),"私有 GC-MS 数据不存在")
class RealPeakTableTests(unittest.TestCase):
    def test_both_workbooks_counts_columns_warnings_and_percentages(self):
        expected = {"HTL-260-oil":98,"HTL-280-oil":91,"HTL-300-oil":89,"HTL-320-oil":100,"HTL-340-oil":103,"Sheet3":89}
        warning_counts = {"HTL-oil(1).xlsx":[3,2,2,2,2,1],"HTL-oil_已标注(1).xlsx":[2,1,1,0,1,1]}
        for name, counts in warning_counts.items():
            path = REAL_ROOT/name
            if not path.is_file():
                self.skipTest("私有工作簿不可用：%s" % name)
            result = tables.import_request({"path":str(path)})
            with self.subTest(file=name):
                self.assertEqual({r["sheet"]:len(r["peaks"]) for r in result["runs"]},expected)
                self.assertEqual([len(r["warnings"]) - len(r["possible_duplicates"]) for r in result["runs"]],counts)
                self.assertEqual([s["sheet"] for s in result["skipped_sheets"]],["汇总"])
                for run in result["runs"]:
                    self.assertIsNone(run["similarity_column"])
                    self.assertTrue(all(p["similarity"] is None for p in run["peaks"]))
                    self.assertEqual(run["columns"]["rt_min"],"保留时间")
                    self.assertEqual(run["columns"]["area"],"峰面积")
                    self.assertAlmostEqual(sum(p["area_pct_computed"] for p in run["peaks"]),100)
                    if "已标注" in name:
                        self.assertTrue(all(p["area_pct"] is None and p["height_pct"] is None for p in run["peaks"]))
                typo = result["runs"][1]["peaks"][10]
                self.assertEqual(typo["formula"],"C12H12N202S")
                self.assertTrue(any("不一致" in w and "C12H12N202S" in w for w in result["runs"][1]["warnings"]))


if __name__ == "__main__":
    unittest.main()
