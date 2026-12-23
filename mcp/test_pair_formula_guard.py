"""A row of uncached Excel formulas must not silently disappear from a pair."""
import csv
import io
import re
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from openpyxl import Workbook

import server
from pair_data import PairInputError, build_pair
from spreadsheet import FORMULA_NOTICE_LIMIT, open_spreadsheet

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pair_samples import sample


class PairFormulaGuard(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        sample(self.root)
        self.args = dict(recipe="kinetics_dsf", reference_group="WT", y_label="Initial rate (mM/s)",
                         left_path=str(self.root / "kinetics.csv"), right_path=str(self.root / "dsf.csv"),
                         output_directory=str(self.root / "result"))

    def workbook(self, side, row, *, single=False, preamble=0):
        source = Path(self.args[side])
        book = Workbook()
        self.addCleanup(book.close)
        ws = book.active
        ws.title = "测量"
        for _ in range(preamble):
            ws.append(["=42"])
        with source.open(encoding="utf-8-sig") as f:
            header, *values = csv.reader(f)
        ws.append(header)
        for line in values:
            ws.append([float(x) for x in line])
        if row is not None:
            for cell in ws[row + preamble]:
                if not single or cell.column == 2:
                    cell.value = "=" + str(cell.value)
        path = source.with_suffix(".xlsx")
        book.save(path)
        self.args[side] = str(path)
        return book, path

    def rejected(self, field):
        response = server.tool_figure_data_pair(self.args)
        self.assertEqual(response.get("status"), "needs_input")
        self.assertEqual(response["field"], field)
        self.assertFalse(response["retry_unchanged"])
        self.assertFalse(Path(self.args["output_directory"]).exists())
        return response

    def test_uncached_formula_row_on_either_side(self):
        base = self.args.copy()
        for side, row, width in (("left_path", 5, 7), ("right_path", 19, 3)):
            with self.subTest(side=side):
                self.args = dict(base, output_directory=str(self.root / side))
                self.workbook(side, row)
                result = self.rejected(side)
                self.assertEqual(result["error_code"], "PAIR_FORMULA_CACHE_MISSING")
                self.assertEqual(result["sheet_name"], "测量")
                self.assertEqual(result["missing_count"], width)
                self.assertEqual(result["cells"], [f"{c}{row}" for c in "ABCDEFG"[:width]])
                self.assertIn("重算", result["error"])

    def test_first_last_and_missing_beyond_notice_limit(self):
        book, path = self.workbook("right_path", 2, preamble=FORMULA_NOTICE_LIMIT + 1)
        ws = book.active
        last = ws.max_row
        for cell in ws[last]:
            cell.value = "=" + str(cell.value)
        book.save(path)
        self.args["right_header_row"] = FORMULA_NOTICE_LIMIT + 2
        first = self.args["right_header_row"] + 1
        result = self.rejected("right_path")
        self.assertEqual(result["missing_count"], 6)
        self.assertEqual(result["cells"], [f"{c}{r}" for r in (first, last) for c in "ABC"])

    def test_many_missing_formulas_bound_addresses_but_report_total(self):
        book, path = self.workbook("right_path", None)
        for _ in range(FORMULA_NOTICE_LIMIT + 1):
            book.active.append(["=1", "=2", "=3"])
        book.save(path)
        result = self.rejected("right_path")
        self.assertEqual(result["missing_count"], 3 * (FORMULA_NOTICE_LIMIT + 1))
        self.assertEqual(len(result["cells"]), FORMULA_NOTICE_LIMIT)

    def test_single_uncached_cell_still_uses_numeric_diagnostic(self):
        self.workbook("left_path", 5, single=True)
        result = self.rejected("left_path")
        self.assertEqual(result["error_code"], "PAIR_INVALID_VALUE")
        self.assertEqual((result["column"], result["data_row"]), ("WT_1", 4))

    def test_blank_rows_unrelated_formulas_and_cached_results(self):
        expected = server.tool_figure_data_pair(self.args)
        self.assertEqual(expected["status"], "ready_for_review")
        book, path = self.workbook("left_path", 5, preamble=1)
        ws = book.active
        ws.insert_rows(4, 2)
        ws["Z4"] = "=42"
        book.create_sheet("其他")["A5"] = "=42"
        book.save(path)
        # Give only the seven measured constants numeric cached values.
        with zipfile.ZipFile(io.BytesIO(path.read_bytes())) as src, zipfile.ZipFile(path, "w") as dst:
            for item in src.infolist():
                xml = src.read(item)
                if item.filename == "xl/worksheets/sheet1.xml":
                    xml, count = re.subn(
                        rb'(<c r="[A-G]8"[^>]*><f>([^<]+)</f><v>)(</v>)',
                        rb'\1\2\3', xml)
                    self.assertEqual(count, 7)
                dst.writestr(item, xml)
        table = open_spreadsheet(path, sheet="测量", header_row=2)
        self.assertEqual(table["source_info"]["formula_cache_missing"], 2)
        self.assertEqual(table["source_info"]["row_gaps"], [[1, 6]])
        self.args.update(left_header_row=2, left_sheet="测量", output_directory=str(self.root / "cached"))
        result = server.tool_figure_data_pair(self.args)
        self.assertEqual(result["status"], "ready_for_review")
        self.assertEqual((self.root / "result/figure.svg").read_bytes(),
                         (self.root / "cached/figure.svg").read_bytes())
        # A later save without recalculation must stop both refresh and replay.
        book.save(path)
        self.args["output_directory"] = str(self.root / "blocked")
        for key in ("left_header_row", "left_sheet", "reference_group", "y_label"):
            del self.args[key]
        with self.assertRaises(PairInputError) as err:
            build_pair(server, self.args, replay=result)
        self.assertEqual(err.exception.response["error_code"], "PAIR_FORMULA_CACHE_MISSING")
        self.args["refresh_from"] = str(self.root / "cached/pair.json")
        self.assertEqual(self.rejected("left_path")["error_code"], "PAIR_FORMULA_CACHE_MISSING")
