"""Workbook identity across pair creation, refresh, strict replay and lineage."""
import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook, load_workbook

import server
from pair_data import build_pair, PairInputError
from spreadsheet import _select_sheet, WorksheetSelectionError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pair_samples import sample


class PairWorkbookBinding(unittest.TestCase):
    def test_valid_but_wrong_source_address_is_not_projected_or_exported(self):
        from copy import deepcopy
        from pair_review import verify_measurements

        book = self.book(self.base, ("原始表", self.base, "visible"), stem="kinetics", offset=2)
        args = self.args(str(self.base / "dsf.csv"), "bound", left_path=book,
                         left_header_row=3, **self.init)
        self.assertTrue(server.tool_figure_data_pair(args)["ok"])
        saved = json.loads((self.root / "bound/figure.figureproj.json").read_bytes())["doc"]

        def lookup(doc, mode):
            return server.tool_figure_lineage(dict(doc=doc, reply_mode=mode,
                lookup=dict(element_id="plot-a", source_row=0)))

        verify_measurements(saved)
        self.assertEqual(lookup(saved, "compact")["lookup"]["matches"][0]["sheet_row"], 4)
        for mutation in ("rows", "columns", "header", "gaps", "fingerprint", "missing"):
            with self.subTest(mutation=mutation):
                doc = deepcopy(saved)
                data = next(e for e in doc["elements"] if e["id"] == "plot-a")["chart"]["data"]
                cells, info = data["source_cells"], data["source_info"]
                if mutation == "rows":
                    cells[0]["row"], cells[1]["row"] = cells[1]["row"], cells[0]["row"]
                elif mutation == "columns":
                    cells[0]["columns"] = cells[-1]["columns"]
                elif mutation == "header":
                    info["header_row"] += 1
                elif mutation == "gaps":
                    info["row_gaps"] = [[0, 6]]
                elif mutation == "fingerprint":
                    info["original_fingerprint"]["sha256"] = "0" * 64
                else:
                    del data["source_cells"]
                for mode in ("compact", "full"):
                    report = lookup(doc, mode)
                    self.assertEqual(report["status"], "issues_found")
                    self.assertIn("PAIR_SOURCE_CHANGED", {item["code"] for item in report["issues"]})
                    self.assertNotIn("sheet_row", report["lookup"]["matches"][0])
                with self.assertRaisesRegex(ValueError, "PAIR_SOURCE_CHANGED"):
                    verify_measurements(doc)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.base = self.root / "base"
        self.next = self.root / "next"
        sample(self.base)
        sample(self.next, second_batch=True)
        self.left = self.base / "kinetics.csv"
        self.opts = dict(recipe="kinetics_dsf", left_path=str(self.left))
        self.init = dict(reference_group="WT", y_label="Initial rate (mM/s)")

    def book(self, folder, *tabs, stem="dsf", offset=0):
        book = Workbook()
        book.remove(book.active)
        for name, source, state in tabs:
            ws = book.create_sheet(name)
            ws.sheet_state = state
            for _ in range(offset):
                ws.append(["Instrument", "synthetic"])
            with (source / (stem + ".csv")).open(encoding="utf8") as inp:
                header, *rows = csv.reader(inp)
            ws.append(header)
            for row in rows:
                ws.append([float(x) for x in row])
        book.active = next(i for i, ws in enumerate(book.worksheets) if ws.sheet_state == "visible")
        path = folder / (stem + ".xlsx")
        book.save(path)
        book.close()
        return str(path)

    def args(self, source, name, **settings):
        return {**self.opts, "right_path": source,
                "output_directory": str(self.root / name), **settings}

    def rejected(self, source, field, **settings):
        args = self.args(source, "blocked", **settings)
        result = server.tool_figure_data_pair(args)
        self.assertEqual(result.get("status"), "needs_input", str(result)[:250])
        self.assertEqual(result["field"], field)
        self.assertFalse(result["retry_unchanged"])
        self.assertFalse(Path(args["output_directory"]).exists())
        return result

    def test_generated_suffix_cannot_reverse_group_identity(self):
        # The genuine target's name is also what a generic spreadsheet reader
        # would invent for a second copy of the reference column.
        ref, target = "WT RFU", "WT RFU_2"
        with self.left.open(encoding="utf8") as stream:
            _, *values = csv.reader(stream)
        with self.left.open("w", encoding="utf8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["Substrate (mM)"] +
                            [f"{g}_{k}" for g in (ref, target) for k in range(1, 4)])
            writer.writerows(values)
        src = self.book(self.base, ("Data", self.base, "visible"))
        book = load_workbook(src)
        self.addCleanup(book.close)
        sheet = book.active
        sheet["B1"], sheet["C1"] = ref, target
        book.save(src)
        init = dict(self.init, reference_group=ref)
        original = server.tool_figure_data_pair(self.args(src, "first", **init))
        self.assertEqual(original["metrics"]["delta_tm"], -6.5)
        for _, b, c in sheet.rows:
            b.value, c.value = c.value, b.value
        sheet["B1"] = "  " + ref + " "
        book.save(src)
        prior = str(self.root / "first/pair.json")
        project = str(self.root / "first/figure.figureproj.json")
        for options in ({"refresh_from": prior}, {"refresh_project": project}, init):
            with self.subTest(options=options):
                result = self.rejected(src, "right_path", **options)
                self.assertEqual(result["error_code"], "PAIR_HEADER_INVALID")
                self.assertEqual(result["next_action"], "review_columns")
                self.assertEqual(result["cells"], ["B1", "C1"])
                self.assertEqual(result["sheet_name"], "Data")
                self.assertNotIn("metrics", result)
        with self.assertRaises(PairInputError) as err:
            build_pair(server, self.args(src, "replay"), replay=original)
        self.assertEqual(err.exception.response["error_code"], "PAIR_HEADER_INVALID")
        sheet["B1"] = target
        book.save(src)
        fixed = server.tool_figure_data_pair(self.args(src, "fixed", refresh_from=prior))
        self.assertEqual(fixed["metrics"]["tm"], original["metrics"]["tm"])
        self.assertEqual(fixed["metrics"]["delta_tm"], -6.5)
        self.assertEqual((self.root/"first/figure.svg").read_bytes(),
                         (self.root/"fixed/figure.svg").read_bytes())

    def test_blank_and_repeated_headers_use_real_sheet_coordinates(self):
        src = self.book(self.base, ("Rates", self.base, "visible"), stem="kinetics", offset=2)
        self.opts["left_path"] = src
        book = load_workbook(src)
        self.addCleanup(book.close)
        for value, cells in [(None, ["C3"]), (book.active["B3"].value, ["B3", "C3"])]:
            with self.subTest(value=value):
                book.active["C3"] = value
                book.save(src)
                bad = self.rejected(str(self.base/"dsf.csv"), "left_path",
                                    left_header_row=3, **self.init)
                self.assertEqual(bad["error_code"], "PAIR_HEADER_INVALID")
                self.assertEqual(bad["sheet_name"], "Rates")
                self.assertEqual(bad["cells"], cells)
                self.assertTrue(all(c in bad["error"] for c in cells))

    def test_interrupted_pair_audit_keeps_both_bundle_statuses_partial(self):
        from unittest.mock import patch
        src = self.book(self.base, ("Data", self.base, "visible"))
        with patch("pair_data.audit_pair", side_effect=OSError("audit interrupted")):
            with self.assertRaisesRegex(server.ToolError, "audit interrupted"):
                server.tool_figure_data_pair(self.args(src, "interrupted", **self.init))
        for name in ("result.json", "manifest.json"):
            record = json.loads((self.root / "interrupted" / name).read_bytes())
            self.assertEqual(record["status"], "partial")

    def test_hidden_old_sheet_does_not_freeze_both_absolute_temperatures(self):
        prior = self.book(self.base, ("Data", self.base, "visible"))
        current = self.book(self.next, ("Old", self.base, "hidden"), ("Data", self.next, "visible"))
        first = server.tool_figure_data_pair(self.args(prior, "first", **self.init))
        self.assertEqual(first["metrics"]["tm"], {"WT":59, "K142A":52.5})
        original = (self.root / "first/pair.json").read_bytes()
        for setting, filename in (("refresh_from", "pair.json"), ("refresh_project", "figure.figureproj.json")):
            with self.subTest(setting=setting):
                args = self.args(current, setting, **{setting: str(self.root / "first" / filename)})
                result = server.tool_figure_data_pair(args)
                self.assertTrue(result["ok"], str(result)[:250])
                self.assertEqual(result["metrics"]["tm"], {"WT":60, "K142A":53.5})
                self.assertEqual(result["metrics"]["delta_tm"], first["metrics"]["delta_tm"])
                self.assertEqual(result["worksheets"], {"right": {"sheet_name":"Data", "header_row":1}})
                self.assertEqual(result["replay"]["inputs"][1]["sheet_name"], "Data")
                dest = Path(args["output_directory"])
                self.assertNotEqual((dest/"figure.svg").read_bytes(), (self.root/"first/figure.svg").read_bytes())
                doc = json.loads((dest/"figure.figureproj.json").read_bytes())["doc"]
                lookup = {"element_id": "plot-b", "source_row": 0}
                hit = server.tool_figure_lineage(dict(doc=doc, lookup=lookup, reply_mode="compact"))
                row = hit["lookup"]["matches"][0]
                self.assertEqual((row["sheet_name"],row["sheet_row"]), ("Data",2))
        self.assertEqual((self.root / "first/pair.json").read_bytes(), original)

    def test_mixed_visible_tabs_require_exact_names_and_replay_header_rows(self):
        left = self.book(self.base, ("Rates", self.base, "visible"), ("Other", self.base, "visible"),
                         stem="kinetics", offset=1)
        right = self.book(self.base, ("Control", self.next, "visible"), ("Data", self.base, "visible"),
                          offset=2)
        self.opts["left_path"] = left
        fail = self.rejected(right, "left_sheet", **self.init)
        self.assertEqual(fail["candidates"], ["Rates", "Other"])
        fail = self.rejected(right, "right_sheet", left_sheet="Rates", left_header_row=2, **self.init)
        self.assertEqual(fail["candidates"], ["Control", "Data"])
        req = self.args(right, "bound", left_sheet="Rates", right_sheet="Data", left_header_row=2,
                        right_header_row=3, **self.init)
        result = server.tool_figure_data_pair(req)
        self.assertTrue(result["ok"], str(result)[:250])
        self.assertEqual(result["worksheets"], {"left": {"sheet_name":"Rates", "header_row":2},
                                                "right": {"sheet_name":"Data", "header_row":3}})
        repeated = build_pair(server, self.args(right, "replay"), replay=result)
        self.assertTrue(repeated["ok"], str(repeated)[:250])
        self.assertEqual(result["replay"], repeated["replay"])
        reordered = self.book(self.next, ("Data", self.next, "visible"), ("Other", self.base, "visible"),
                              offset=2)
        refreshed = server.tool_figure_data_pair(self.args(reordered, "reordered",
                                                refresh_from=str(self.root/"bound/pair.json")))
        self.assertEqual(refreshed["worksheets"], result["worksheets"])
        self.assertEqual(refreshed["metrics"]["tm"], {"WT":60, "K142A":53.5})

    def test_removed_or_hidden_binding_does_not_select_another_visible_sheet(self):
        prior = self.book(self.base, ("Data", self.base, "visible"))
        server.tool_figure_data_pair(self.args(prior, "prior", **self.init))
        settings = {"refresh_from": str(self.root / "prior/pair.json")}
        for state in ("hidden", "veryHidden", None):
            with self.subTest(state=state):
                tabs = [("Renamed",self.next,"visible")]
                if state:
                    tabs.append(("Data",self.base,state))
                current = self.book(self.next, *tabs)
                fail = self.rejected(current, "right_sheet", **settings)
                self.assertEqual(fail["error_code"], "PAIR_SHEET")
                self.assertEqual(fail["candidates"], ["Renamed"])

    def test_hidden_sheet_is_never_an_explicit_pair_target(self):
        path = self.book(self.next, ("Old",self.base,"hidden"), ("Data",self.next,"visible"))
        self.rejected(path,"right_sheet",right_sheet="Old",**self.init)
        self.rejected(path,"right_sheet",right_sheet=0,**self.init)
        self.rejected(path,"right_header_row",right_header_row=True,**self.init)
        self.rejected(path,"left_sheet",left_sheet="Rates",**self.init)
        self.assertEqual(_select_sheet(["Old","Data"], None, visible=["Data"]), "Data")
        with self.assertRaises(WorksheetSelectionError):
            _select_sheet(["Old"], None, visible=[])

    def test_legacy_single_sheet_replays_but_refresh_requires_confirmation(self):
        path = self.book(self.base, ("Data", self.base, "visible"))
        before = server.tool_figure_data_pair(self.args(path, "first", **self.init))
        saved = before["replay"]["inputs"][1]
        saved.pop("sheet_name")
        saved.pop("header_row")
        before.pop("worksheets")
        legacy = self.root/"legacy.json"
        legacy.write_text(json.dumps(before), encoding="utf8")
        replay = build_pair(server, self.args(path, "replayed"), replay=before)
        self.assertTrue(replay["ok"])
        self.rejected(path,"right_sheet",refresh_from=str(legacy))
        confirmed = server.tool_figure_data_pair(self.args(path, "confirmed",
                                                right_sheet="Data", refresh_from=str(legacy)))
        self.assertTrue(confirmed["ok"])
        self.assertEqual(confirmed["worksheets"]["right"]["sheet_name"], "Data")
