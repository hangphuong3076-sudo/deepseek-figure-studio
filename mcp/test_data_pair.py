"""Regression probes for the two data-figure workflows and negative controls."""

from pathlib import Path
import csv
import json
import xml.etree.ElementTree as ET
import re
import sys
import tempfile
import unittest

import server
from pair_data import spectrum, raman, thermal, replicates, caption
from pair_review import readback

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pair_samples import sample
from compare_figures import check_direction


class DataPair(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def test_txt(self):
        raw = "\ufeff# laser: 488 nm\r\nShift\tIntensity\r\n1000 2e1\n1001\t21\n"
        path = self.folder / "data.TXT"
        path.write_bytes(raw.encode())
        preview = server.tool_figure_open_data({"path": str(path)})
        self.assertEqual(preview["columns"], ["Shift", "Intensity"])
        self.assertIn("# laser: 488 nm", preview["source_info"]["headers"])
        data, source = server._parse_data_source_with_info({"path": str(path)})
        self.assertEqual(data["rows"], [[1000, 20], [1001, 21]])
        self.assertEqual(source["sha256"], preview["source_info"]["sha256"])
        doc = server.tool_figure_create({})["doc"]
        out = server.tool_figure_create_chart(
            dict(
                doc=doc,
                chart_type="line",
                data={"path": str(path)},
                mapping=dict(x="Shift", y="Intensity"),
            )
        )
        self.assertEqual(out["source_info"]["headers"], source["headers"])
        for invalid in (b"1000 2\n1001 invalid", b"1 2\n3 NaN", b"1 2\n3 4 5", b"\0", b"# only"):
            with self.assertRaises(ValueError):
                spectrum(invalid)

    def test_txt_paths_agree_even_on_ambiguous_headers_and_empty_cells(self):
        from pair_data import parse_pair_text, PairInputError
        from spectrum_text import workbench_txt

        path = self.folder / "reader.TXT"
        content = b"1000\t120\n1001\t125\n1002\t129\n1003\t100\n"
        for prefix in (b"", b"; Laser 532 nm\n", b"// note\n", b"Shift,Intensity\n",
                       "\ufeff# 采集条件\r\n波数\t强度\r\n".encode()):
            raw = prefix + content
            path.write_bytes(raw)
            generic, source = server._parse_data_source_with_info({"path": str(path)})
            paired, info = parse_pair_text(server, raw, path.name, "right")
            viewer = workbench_txt(raw)
            self.assertEqual(generic["rows"], [[1000, 120], [1001, 125], [1002, 129], [1003, 100]])
            self.assertEqual(generic, paired)
            self.assertEqual(generic, viewer["data"])
            self.assertEqual(source["reader"], "spectrum_text")
            self.assertEqual(source["line_order"], "input")
            self.assertEqual(source["headers"], info["headers"])
            self.assertEqual(source["headers"], viewer["headers"])
            self.assertEqual(source["sha256"], info["sha256"])
        for invalid in (b"1000,Intensity", b"Shift,123", b"\t1000\t120", b"1000\t\t120",
                        b"1000\t120\t", b";123", b";1006;200", b";;123", b"1 2\n;123",
                        b"# \xef\xbf\xbd", b"# \xff", b"1 2\n3 NaN"):
            with self.subTest(row=invalid):
                raw = invalid + b"\n" + content
                path.write_bytes(raw)
                with self.assertRaises(server.ToolError):
                    server.tool_figure_open_data({"path": str(path)})
                with self.assertRaises(PairInputError):
                    parse_pair_text(server, raw, path.name, "right")
                with self.assertRaises(ValueError):
                    workbench_txt(raw)
        self.assertTrue(workbench_txt(b"Group\tValue\nA\t2\nB\t4\n")["header"])
        self.assertFalse(workbench_txt(b"1;2;3\n4;5;6\n")["header"])

    def test_canvas_and_atomic_failure(self):
        doc = server.tool_figure_create({})["doc"]
        op = dict(op="update_canvas", canvas=dict(width_mm=183, height_mm=86))
        out = server.tool_figure_apply_edits(dict(doc=doc, ops=[op]))
        self.assertEqual(out["doc"]["canvas"]["width_mm"], 183)
        rejected = server.tool_figure_apply_edits(dict(doc=doc, ops=[op, dict(op="invent")]))
        self.assertFalse(rejected["ok"])
        self.assertEqual(rejected["doc"], doc)

    def test_real_values_and_invalid_data(self):
        ys = [
            [1000, 1],
            [1100, 1],
            [1280, 1],
            [1322, 4],
            [1400, 1],
            [1530, 1],
            [1602, 7],
            [1640, 1],
            [1770, 1],
            [1900, 1],
        ]
        self.assertEqual(raman(ys)["D"], 1322)
        self.assertEqual(raman(ys)["corrected_ratio"], 0.5)
        ys[3][1] = 2
        self.assertAlmostEqual(raman(ys)["corrected_ratio"], 1 / 6)
        with self.assertRaises(ValueError):
            raman(ys[:-2])
        with self.assertRaises(ValueError):
            replicates(["x", "WT_1"], [[1, 2]])
        with self.assertRaises(ValueError):
            thermal(["T", "A", "B"], [[i, i, i] for i in range(6)], "A")

    def test_create_chart_error_parameter(self):
        doc = server.tool_figure_create(dict(width_mm=140, height_mm=100))["doc"]
        args = dict(
            doc=doc,
            chart_type="line",
            mapping=dict(x="x", y="v"),
            data=dict(csv="x,v,sd\n0,3,1\n1,5,2\n"),
            point_errors=dict(column="sd", spread="SD"),
        )
        result = server.tool_figure_create_chart(args)
        self.assertEqual(server._render_svg(result["doc"]).count('data-chart-part="error-bar"'), 2)
        args["point_errors"]["column"] = "missing"
        with self.assertRaises(server.ToolError):
            server.tool_figure_create_chart(args)

    def test_native_bars(self):
        doc = server.tool_figure_create(dict(width_mm=140, height_mm=100))["doc"]
        for kind in ("line", "line_multi", "scatter"):
            data = dict(
                columns=["x", "v", "group", "sd"],
                rows=[[0, 1, "a", 2], [1, 3, "a", 1], [2, 4, "b", 0]],
            )
            el = server.bcall(
                "data.make_chart_element",
                chart_type=kind,
                data=data,
                mapping=dict(x="x", y="v", group="group", error="sd"),
            )
            doc["elements"] = [el]
            self.assertNotIn('data-chart-part="error-bar"', server._render_svg(doc))
            el["chart"]["statistics"] = dict(
                uncertainty_source="column", spread="SD", uncertainty_column="sd"
            )
            self.assertEqual(server._render_svg(doc).count('data-chart-part="error-bar"'), 3)
            el["chart"]["data"]["inline"]["rows"][1][-1] = -1
            with self.assertRaisesRegex(Exception, "非负"):
                server._render_svg(doc)

    def test_repeat_and_moved_peak(self):
        sample(self.folder)
        path = self.folder / "raman_ru_nc.txt"

        def render(name):
            out = self.folder / name
            result = server.tool_figure_data_pair(
                dict(
                    recipe="her_raman",
                    left_path=str(self.folder / "her_polarization.csv"),
                    right_path=str(path),
                    output_directory=str(out),
                )
            )
            self.assertTrue(result["ok"], result)
            return result, ET.parse(out / "figure.svg").getroot()

        original, svg = render("one")
        repeat, _ = render("two")
        self.assertEqual(original["replay"], repeat["replay"])
        # Move just one peak, without changing any x coordinate or other panel.
        lines = path.read_text(encoding="utf8").splitlines()
        lines = ["1370\t1100" if row.startswith("1370\t") else row for row in lines]
        path.write_text("\n".join(lines), encoding="utf8")
        changed, moved = render("changed")
        self.assertEqual(changed["metrics"]["D"], 1370)
        self.assertNotEqual(
            changed["metrics"]["corrected_ratio"], original["metrics"]["corrected_ratio"]
        )
        for ext in ("svg", "png", "pdf"):
            self.assertNotEqual(
                original["replay"]["outputs"][ext], changed["replay"]["outputs"][ext]
            )

        def left(root):
            return ET.tostring(root.find(".//{*}g[@data-fig-id='plot-a']"))

        self.assertEqual(left(svg), left(moved))
        self.assertIn("1370", "".join(moved.find(".//{*}text[@data-fig-id='peak-D']").itertext()))

    def dsf(self, folder, **settings):
        return dict(
            recipe="kinetics_dsf",
            left_path=str(self.folder / "kinetics.csv"),
            right_path=str(self.folder / "dsf.csv"),
            output_directory=str(self.folder / folder),
            **settings,
        )

    def reorder(self, file, indices):
        path = self.folder / file
        rows = list(csv.reader(path.read_text(encoding="utf8").splitlines()))
        with path.open("w", encoding="utf8", newline="") as f:
            csv.writer(f).writerows([[r[i] for i in indices] for r in rows])

    def test_reference_asks_once_without_files(self):
        sample(self.folder)
        for kwargs, code in [
            ({}, "DSF_REFERENCE_REQUIRED"),
            ({"reference_group": "unknown"}, "DSF_REFERENCE_UNKNOWN"),
        ]:
            reply = server._handle_tools_call(
                dict(name="figure_data_pair", arguments=self.dsf("new", **kwargs))
            )
            self.assertTrue(reply["isError"])
            result = json.loads(reply["content"][0]["text"])
            self.assertEqual(result["error_code"], code)
            self.assertEqual(result["candidates"], ["WT", "K142A"])
            self.assertFalse(result["retry_unchanged"])
            self.assertFalse((self.folder / "new").exists())
        path = self.folder / "dsf.csv"
        path.write_text(path.read_text(encoding="utf8").replace("WT", "Sample"), encoding="utf8")
        result = server.tool_figure_data_pair(self.dsf("new", reference_group="WT"))
        self.assertEqual(result["error_code"], "DSF_GROUP_MISMATCH")
        self.assertFalse((self.folder / "new").exists())

    def test_invalid_numeric_cell_locates_source(self):
        sample(self.folder)
        path = self.folder / "kinetics.csv"
        rows = path.read_text(encoding="utf8").splitlines()
        cells = rows[2].split(",")
        cells[2] = "missing"
        rows[2] = ",".join(cells)
        path.write_text("\n".join(rows), encoding="utf8")
        result = server.tool_figure_data_pair(self.dsf("bad-cell", reference_group="WT"))
        self.assertEqual(result["error_code"], "PAIR_INVALID_VALUE")
        self.assertEqual(
            (result["field"], result["column"], result["data_row"]), ("left_path", "WT_2", 2)
        )
        self.assertFalse((self.folder / "bad-cell").exists())

    def test_her_refresh_and_replay_failure(self):
        from pair_data import build_pair

        sample(self.folder)
        args = dict(
            recipe="her_raman",
            left_path=str(self.folder / "her_polarization.csv"),
            right_path=str(self.folder / "raman_ru_nc.txt"),
            output_directory=str(self.folder / "her"),
        )
        initial = server.tool_figure_data_pair(args)
        self.reorder("her_polarization.csv", [0, 3, 2, 1, 4])
        fresh = server.tool_figure_data_pair(
            dict(
                args,
                output_directory=str(self.folder / "second"),
                refresh_from=str(self.folder / "her" / "pair.json"),
            )
        )
        self.assertTrue(fresh["ok"], fresh)
        self.assertEqual(fresh["replay"]["outputs"], initial["replay"]["outputs"])
        with self.assertRaisesRegex(ValueError, "原始文件已变化"):
            build_pair(
                server, dict(args, output_directory=str(self.folder / "different")), replay=initial
            )
        fresh["replay"]["outputs"]["pdf"] = "0" * 64
        failure = build_pair(
            server, dict(args, output_directory=str(self.folder / "fail")), replay=fresh
        )
        self.assertFalse(failure["ok"])
        for file in ("result.json", "manifest.json", "pair.json"):
            self.assertEqual(
                json.loads((self.folder / "fail" / file).read_text(encoding="utf8"))["status"],
                "partial",
            )

    def test_direction_invariant_to_column_order(self):
        sample(self.folder)
        original = server.tool_figure_data_pair(self.dsf("base", reference_group="WT"))
        self.assertTrue(original["ok"], original)
        for run, file, indices in [
            ("right", "dsf.csv", [0, 2, 1]),
            ("both", "kinetics.csv", [0, 6, 5, 4, 3, 2, 1]),
        ]:
            self.reorder(file, indices)
            result = server.tool_figure_data_pair(self.dsf(run, reference_group="WT"))
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["metrics"]["order"], ["K142A", "WT"])
            self.assertEqual(result["metrics"]["delta_tm"], -6.5)
            self.assertEqual(original["replay"]["outputs"], result["replay"]["outputs"])
            with (self.folder / run / "content_map.csv").open(encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    if row["panel"] == "plot-a":
                        self.assertEqual(
                            set(row["columns"].split("|")),
                            {row["series"] + "_" + str(i) for i in (1, 2, 3)},
                        )
                    else:
                        self.assertEqual(row["columns"], row["series"])
        inverse = server.tool_figure_data_pair(self.dsf("inverse", reference_group="K142A"))
        self.assertTrue(inverse["ok"], inverse)
        self.assertEqual(inverse["metrics"]["delta_tm"], 6.5)
        with self.assertRaisesRegex(ValueError, "比较方向"):
            check_direction(inverse["metrics"], "WT")
        with self.assertRaisesRegex(ValueError, "ΔTm"):
            check_direction(dict(original["metrics"], delta_tm=6.5), "WT")
        for name, text in (("both", "K142A − WT) = -6.50"), ("inverse", "WT − K142A) = +6.50")):
            root = ET.parse(self.folder / name / "figure.svg").getroot()
            self.assertIn(text, "".join(root.itertext()))
            self.assertIn(text, (self.folder / name / "caption.txt").read_text(encoding="utf8"))
            paths = root.findall(".//{*}path[@data-chart-part='series']")
            self.assertEqual(len(paths), 4)
            self.assertEqual(len({p.get("stroke") for p in paths}), 2)
            colours = {p.get("data-series-key"): p.get("stroke") for p in paths}
            self.assertTrue(
                all(colours[p.get("data-series-key")] == p.get("stroke") for p in paths)
            )
            if name == "both":
                baseline = colours
            else:
                self.assertEqual(colours, baseline)

    def test_refresh_preserves_settings_and_recomputes(self):
        sample(self.folder)
        initial = server.tool_figure_data_pair(
            self.dsf("base", reference_group="WT", y_label="Rate (a.u.)")
        )
        path = self.folder / "dsf.csv"
        groups = path.read_text(encoding="utf8").splitlines()
        # Shift the sampled temperatures by 1 °C, keeping the sample identities.
        path.write_text(
            "\n".join(
                [groups[0]]
                + [str(float(s.split(",")[0]) + 1) + "," + s.split(",", 1)[1] for s in groups[1:]]
            ),
            encoding="utf8",
        )
        prior = self.folder / "base" / "pair.json"
        before = prior.read_bytes()
        new = server.tool_figure_data_pair(self.dsf("updated", refresh_from=str(prior)))
        self.assertTrue(new["ok"], new)
        self.assertEqual(new["metrics"]["tm"], {"WT": 60, "K142A": 53.5})
        self.assertEqual(new["replay"]["labels"], initial["replay"]["labels"])
        self.assertEqual(new["refresh"]["changed_inputs"], ["dsf.csv"])
        self.assertNotEqual(new["replay"]["outputs"]["png"], initial["replay"]["outputs"]["png"])
        self.assertEqual(prior.read_bytes(), before)
        path.write_text(path.read_text(encoding="utf8").replace("WT", "Other"), encoding="utf8")
        bad = server.tool_figure_data_pair(self.dsf("bad", refresh_from=str(prior)))
        self.assertEqual(bad["error_code"], "PAIR_SCHEMA_CHANGED")
        self.assertFalse((self.folder / "bad").exists())
        legacy = json.loads(before)
        del legacy["replay"]["bindings"]
        old = self.folder / "old.json"
        old.write_text(json.dumps(legacy), encoding="utf8")
        blocked = server.tool_figure_data_pair(self.dsf("old", refresh_from=str(old)))
        self.assertEqual(blocked["error_code"], "PAIR_LEGACY")

    def test_fail_on_collision_tamper_and_output_reuse(self):
        sample(self.folder)
        out = self.folder / "new"
        args = dict(
            recipe="her_raman",
            left_path=str(self.folder / "her_polarization.csv"),
            right_path=str(self.folder / "raman_ru_nc.txt"),
            output_directory=str(out),
        )
        self.assertTrue(server.tool_figure_data_pair(args)["ok"])
        with self.assertRaisesRegex(server.ToolError, "空输出目录"):
            server.tool_figure_data_pair(args)
        doc = json.loads((out / "figure.figureproj.json").read_text(encoding="utf8"))["doc"]
        svg = (out / "figure.svg").read_text(encoding="utf8")
        doc["elements"].append(caption("note-long", "Raman spectrum", 106, 1.7, 34, 9))
        self.assertIn(
            "其他文字相交", str(server.tool_figure_check({"doc": doc})["rendered_layout"])
        )
        doc["elements"].pop()
        missing = svg.replace('data-chart-part="baseline"', 'data-chart-part="gone"')
        self.assertEqual(readback(missing, doc, out / "hidden.csv")["status"], "issue")
        wrong = re.sub(r'(<path d="M )[-.\d]+', r"\g<1>55", svg, count=1)
        self.assertEqual(readback(wrong, doc, out / "bad.csv")["status"], "issue")
        self.assertEqual(
            server.tool_figure_check({"doc": doc})["rendered_layout"]["status"], "pass"
        )
        doc["elements"].append(caption("collision", "OVERLAP", 102, 13, 24, 10))
        checked = server.tool_figure_check({"doc": doc})
        self.assertIsNotNone(checked["rendered_layout"]["overlap_mm"])
        doc["elements"][-1]["transform"]["x"] = -2
        self.assertIn("越界", str(server.tool_figure_check({"doc": doc})["rendered_layout"]))
        doc["elements"][-1]["transform"]["x"] = 20
        plot = next(e for e in doc["elements"] if e["id"] == "plot-a")
        from pair_review import verify_measurements
        import viewer

        plot["style"]["fontSizePt"] = 8
        verify_measurements(doc)
        # Browser JSON serialization changes integral floats into ints.
        table = plot["chart"]["data"]["inline"]["rows"]
        table[0][0] = int(table[0][0])
        verify_measurements(doc)
        table[0][1] += 1
        self.assertIn("PAIR_DATA_CHANGED", server.tool_figure_check({"doc": doc})["error"])
        with self.assertRaisesRegex(server.ToolError, "PAIR_DATA_CHANGED"):
            server.tool_figure_export(dict(doc=doc, format="svg", path=str(out / "stale.svg")))
        with self.assertRaisesRegex(server.ToolError, "PAIR_DATA_CHANGED"):
            server.tool_figure_export_bundle(dict(doc=doc, output_directory=str(out / "stale")))
        with self.assertRaisesRegex(ValueError, "PAIR_DATA_CHANGED"):
            handler = object.__new__(viewer.ViewerHandler)
            handler._export_common(dict(doc=doc, format="svg"), False)
        self.assertFalse((out / "stale.svg").exists())
        self.assertIn(
            "IMPORTED_VALUES_CHANGED", str(server.tool_figure_lineage({"doc": doc})["issues"])
        )


if __name__ == "__main__":
    unittest.main()
