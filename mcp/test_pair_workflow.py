"""End-to-end invariants at the shared workbench, MCP and edit boundaries."""

from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

import server
from pair_data import PairInputError, build_pair, preview_pair

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pair_samples import demo, sample
from compare_figures import control_annotations


class Workflow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        sample(self.root)
        self.left = self.root / "her_polarization.csv"
        self.right = self.root / "raman_ru_nc.txt"
        self.params = dict(
            recipe="her_raman",
            left_path=str(self.left),
            right_path=str(self.right),
            output_directory=str(self.root / "result"),
        )

    def test_workbook_pair_lineage_uses_input_row_after_grouping_and_reordering(self):
        import csv
        from openpyxl import Workbook
        from pair_data import compose_pair

        sources = []
        for name in ("kinetics", "dsf"):
            with (self.root / (name + ".csv")).open(encoding="utf8") as stream:
                header, *rows = list(csv.reader(stream))
            book = Workbook()
            sheet = book.active
            sheet.title = name
            sheet.append(header)
            sheet.append([float(x) for x in rows[0]])
            sheet.append([])
            for row in rows[1:]:
                sheet.append([float(x) for x in row])
            path = self.root / (name + ".xlsx")
            book.save(path)
            book.close()
            sources.append(server._parse_data_source_with_info({"path": str(path)}))
        doc = compose_pair(server, dict(recipe="kinetics_dsf", reference_group="WT"), sources).doc
        for key, sheet, (table, _) in zip(("plot-a", "plot-b"), ("kinetics", "dsf"), sources):
            for index, row in ((0, 2), (1, 4), (len(table["rows"]) + 1, 4)):
                lookup = {"element_id": key, "source_row": index}
                found = server.tool_figure_lineage(dict(doc=doc, lookup=lookup, reply_mode="compact"))
                match = found["lookup"]["matches"][0]
                self.assertEqual((match["sheet_name"], match["sheet_row"]), (sheet, row))

    def body(self):
        def upload(p):
            return dict(name=p.name, text=p.read_bytes().decode("utf8"))

        return dict(recipe="her_raman", left=upload(self.left), right=upload(self.right))

    def rejects(self, expected, field):
        response = server.tool_figure_data_pair(self.params)
        self.assertEqual(response.get("error_code"), expected, str(response)[:300])
        self.assertEqual(response["field"], field)
        self.assertFalse(response["retry_unchanged"])
        self.assertFalse((self.root / "result").exists())
        with self.assertRaises(PairInputError) as ctx:
            preview_pair(server, self.body())
        self.assertEqual(ctx.exception.response, response)
        return response

    def test_missing_control_labels_fail_even_when_values_are_correct(self):
        svg = self.root / "test.svg"
        svg.write_text(
            "<svg><text>D 1320</text><text>G 1580</text><text>Raw ID/IG = 0.8000</text></svg>",
            encoding="utf8",
        )
        with self.assertRaisesRegex(ValueError, "corrected"):
            control_annotations(
                svg, "her_raman", dict(D=1320, G=1580, raw_ratio=0.8, corrected_ratio=0.7)
            )

    def test_demo_includes_negative_control_and_wont_overwrite(self):
        folder = self.root / "demo"
        demo(folder)
        with self.assertRaises(FileExistsError):
            demo(folder)
        result = server.tool_figure_data_pair(
            dict(
                recipe="kinetics_dsf",
                reference_group="WT",
                left_path=str(folder / "batch-01/kinetics.csv"),
                right_path=str(folder / "check-units/fahrenheit.csv"),
                output_directory=str(folder / "rejected"),
            )
        )
        self.assertEqual(result["error_code"], "PAIR_UNIT_CONFLICT")
        self.assertFalse((folder / "rejected").exists())

    def test_shared_source_and_results(self):
        self.left.write_bytes(b"\xef\xbb\xbf" + self.left.read_bytes())
        self.right.write_bytes(b"\xef\xbb\xbf" + self.right.read_bytes())
        preview = preview_pair(server, self.body())
        self.assertFalse((self.root / "result").exists())
        with patch.object(server, "_render_svg", wraps=server._render_svg) as render:
            result = server.tool_figure_data_pair(self.params)
        # First locate the peaks, then render the annotated figure exactly once.
        self.assertEqual(render.call_count, 2)
        self.assertTrue(result["ok"])
        self.assertEqual(preview["metrics"], result["metrics"])
        self.assertEqual(
            [s["sha256"] for s in preview["doc"]["meta"]["data_sources"]],
            [s["sha256"] for s in result["replay"]["inputs"]],
        )
        self.assertEqual(preview["warnings"], result["warnings"])
        self.assertEqual(
            preview["caption"],
            (self.root / "result/caption.txt").read_text(encoding="utf8").rstrip("\n"),
        )

    def test_no_path_in_preview(self):
        for extra in (
            {"left_path": str(self.left)},
            {"left": {"name": "../x.csv", "text": "foo"}},
            {"right": {"path": str(self.right)}},
        ):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                preview_pair(server, {**self.body(), **extra})

    def test_duplicate_missing_or_numeric_header(self):
        rows = "\n-0.1,-10,-20\n-0.2,-30,-60\n-0.3,-100,-110"
        x = "Potential (V vs. RHE)"
        for header in ("0,-1,-2", x + ",Pt/C,Pt/C", x + ",Pt/C", x + ",,Pt/C", x + ",Pt/C, Pt/C "):
            with self.subTest(header=header):
                self.left.write_text(header + rows, encoding="utf8")
                self.rejects("PAIR_HEADER_INVALID", "left_path")
        ordinary = server.bcall("data.parse_csv", text=x + ",Pt/C,Pt/C" + rows)
        self.assertNotIn("rawHeader", ordinary)
        self.assertEqual(ordinary["columns"][2], "Pt/C_2")

    def test_bad_quotes_duplicate_measurement(self):
        header = 'Potential (V vs. RHE),"Pt/C, batch A",Ru-NC\n'
        self.left.write_text(header + '"-0.0"2,-10,-20\n-0.2,-30,-60', encoding="utf8")
        self.rejects("PAIR_TEXT_FORMAT", "left_path")
        self.left.write_text(header + '"-0.2",-10,-20\n-0.2,-30,-60', encoding="utf8")
        details = self.rejects("PAIR_DUPLICATE_X", "left_path")
        self.assertEqual([details["first_row"], details["data_row"]], [1, 2])

    def test_spectrum_empty_tab_and_replacement_character(self):
        data = self.right.read_text(encoding="utf8")
        for corrupted in (
            data.replace("1352\t", "1352\t\t"),
            data.replace("1352\t", "\t1352\t"),
            "# bad\ufffd\n" + data,
        ):
            self.assertNotEqual(corrupted, data)
            self.right.write_text(corrupted, encoding="utf8")
            self.rejects("PAIR_TEXT_FORMAT", "right_path")

    def test_raman_missing_window_or_tied_peak(self):
        lines = self.right.read_text(encoding="utf8").splitlines()
        self.right.write_text(
            "\n".join(l for l in lines if l.startswith("#") or float(l.split()[0]) > 1200),
            encoding="utf8",
        )
        self.assertEqual(self.rejects("RAMAN_BASELINE", "right_path")["counts"][0], 0)
        self.right.write_text(
            "\n".join(
                l.split()[0] + "\t2000" if l.startswith(("1352\t", "1354\t")) else l for l in lines
            ),
            encoding="utf8",
        )
        self.assertEqual(self.rejects("RAMAN_AMBIGUOUS_PEAK", "right_path")["peak"], "D")

    def test_unplaceable_legend(self):
        self.left.write_text(
            self.left.read_text(encoding="utf8").replace("Pt/C", "W" * 90), encoding="utf8"
        )
        self.rejects("PAIR_LEGEND_NO_SPACE", "legend")

    def test_long_dsf_names_use_a_separate_line_and_replay(self):
        def renamed(name, target):
            path = self.root / name
            text = path.read_text(encoding="utf8").replace("WT", "WT-control-A")
            path.write_text(text.replace("K142A", target), encoding="utf8")
            return str(path)

        target = "K142A-variant-B"
        args = dict(
            recipe="kinetics_dsf", reference_group="WT-control-A",
            left_path=renamed("kinetics.csv", target), right_path=renamed("dsf.csv", target),
            output_directory=str(self.root / "long"),
        )
        result = server.tool_figure_data_pair(args)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["replay"]["stacked_note"], 1)
        self.assertEqual(result["checks"]["layout"]["status"], "pass")
        self.assertEqual(result["checks"]["data"]["bars"], 18)
        project = json.loads((self.root / "long/figure.figureproj.json").read_bytes())
        items = {el["id"]: el for el in project["doc"]["elements"]}
        note = items["note-b"]
        self.assertEqual(note["text"], "ΔTm (K142A-variant-B − WT-control-A) = -6.50 °C")
        self.assertEqual(note["style"]["fontSizePt"], items["note-a"]["style"]["fontSizePt"])
        self.assertLess(note["transform"]["y"], items["plot-b"]["transform"]["y"])
        del args["reference_group"]
        replay = build_pair(server, dict(args, output_directory=str(self.root / "replay")), replay=result)
        self.assertTrue(replay["ok"], replay)
        self.assertEqual(replay["replay"], result["replay"])

        for key in ("left_path", "right_path"):
            path = Path(args[key])
            path.write_text(path.read_text(encoding="utf8").replace(target, "W" * 80), encoding="utf8")
        impossible = self.root / "too-long"
        error = server.tool_figure_data_pair(
            dict(args, reference_group="WT-control-A", output_directory=str(impossible))
        )
        self.assertEqual(error["error_code"], "PAIR_NOTE_NO_SPACE")
        self.assertFalse(error["retry_unchanged"])
        self.assertFalse(impossible.exists())

    def test_same_line_processing_blocks_before_export(self):
        raw = self.right.read_text(encoding="utf8")
        for line in (
            "# Laser: 633 nm, Normalization: on",
            "# Laser: 633 nm  Normalization: on",
            "# Baseline correction: yes  激光 532 nm",
        ):
            with self.subTest(line=line):
                self.right.write_text(line + "\n" + raw, encoding="utf8")
                self.rejects("PAIR_SIGNAL_CONFLICT", "right_path")

    def test_rate_scale_checked_on_edit_export_and_refresh(self):
        def upload(name):
            return dict(name=name, text=(self.root / name).read_text(encoding="utf8"))

        inputs = dict(recipe="kinetics_dsf", left=upload("kinetics.csv"), right=upload("dsf.csv"))
        original = preview_pair(server, dict(
            inputs, reference_group="WT", y_label="Initial rate (mM/s)"
        ))
        doc = original["doc"]
        axes = next(el for el in doc["elements"] if el["id"] == "plot-a")["chart"]["axes"]
        for label in ("Initial rate (µM/s)", "Initial rate (mM/min)"):
            with self.subTest(label=label):
                axes["yLabel"] = label
                checked = server.tool_figure_check(dict(doc=doc))
                self.assertFalse(checked["ok"])
                self.assertIn("PAIR_UNIT_CONFLICT", [w["code"] for w in checked["warnings"]])
                out = self.root / "wrong-rate"
                with self.assertRaisesRegex(server.ToolError, "初始速率"):
                    server.tool_figure_export(dict(doc=doc, format="svg", out_path=str(out) + ".svg"))
                with self.assertRaisesRegex(server.ToolError, "初始速率"):
                    server.tool_figure_export_bundle(dict(doc=doc, output_directory=str(out)))
                self.assertFalse(out.with_suffix(".svg").exists())
                self.assertFalse(out.exists())
                with self.assertRaises(PairInputError) as caught:
                    preview_pair(server, dict(inputs, previous_doc=doc))
                self.assertEqual(caught.exception.response["error_code"], "PAIR_UNIT_CONFLICT")

        axes["yLabel"] = "初速 (mmol·L⁻¹·s⁻¹)"
        fresh = preview_pair(server, dict(inputs, previous_doc=doc))
        self.assertEqual(fresh["metrics"], original["metrics"])
        self.assertFalse(any("初始速率单位" in w for w in fresh["warnings"]))
        axes["yLabel"] = "Initial rate"
        report = server.tool_figure_check(dict(doc=doc))["annotations"]
        self.assertEqual(report["status"], "needs_review")
        self.assertIn("PAIR_RATE_REVIEW", [w["code"] for w in report["issues"]])
        fresh = preview_pair(server, dict(inputs, previous_doc=doc))
        self.assertTrue(any("初始速率单位" in w for w in fresh["warnings"]))

    def test_concentration_scale_checked_at_export_after_label_edit(self):
        def upload(name):
            return dict(name=name, text=(self.root / name).read_text(encoding="utf8"))

        doc = preview_pair(server, dict(
            recipe="kinetics_dsf", left=upload("kinetics.csv"), right=upload("dsf.csv"),
            reference_group="WT",
        ))["doc"]
        panel = next(el for el in doc["elements"] if el["id"] == "plot-a")
        panel["chart"]["axes"]["xLabel"] = "Substrate (µmol L⁻¹)"
        out = self.root / "wrong-scale"
        with self.assertRaisesRegex(server.ToolError, "浓度单位"):
            server.tool_figure_export_bundle(dict(doc=doc, output_directory=str(out)))
        self.assertFalse(out.exists())

    def test_edited_axes_checked_before_direct_export(self):
        doc = preview_pair(server, self.body())["doc"]
        right = next(el for el in doc["elements"] if el["id"] == "plot-b")
        right["chart"]["axes"]["xLabel"] = "Wavelength (nm)"
        checked = server.tool_figure_check(dict(doc=doc))
        self.assertFalse(checked["ok"])
        self.assertIn("PAIR_UNIT_CONFLICT", [w["code"] for w in checked["warnings"]])
        output = self.root / "wrong.svg"
        with self.assertRaisesRegex(server.ToolError, "cm⁻¹"):
            server.tool_figure_export(dict(doc=doc, format="svg", path=str(output)))
        self.assertFalse(output.exists())

    def test_project_before_style_snapshots_preserves_rate_unit(self):
        def file(name):
            return dict(name=name, text=(self.root / name).read_text(encoding="utf8"))

        inputs = dict(recipe="kinetics_dsf", left=file("kinetics.csv"), right=file("dsf.csv"))
        old = preview_pair(
            server, dict(**inputs, reference_group="WT", y_label="Initial rate (a.u.)")
        )["doc"]
        for key in ("pair_labels", "pair_style_origin", "pair_semantics"):
            del old["meta"][key]
        updated = preview_pair(server, dict(**inputs, previous_doc=old))
        left = next(el for el in updated["doc"]["elements"] if el["id"] == "plot-a")
        self.assertEqual(left["chart"]["axes"]["yLabel"], "Initial rate (a.u.)")
        self.assertEqual(updated["metrics"]["delta_tm"], -6.5)


if __name__ == "__main__":
    unittest.main()
