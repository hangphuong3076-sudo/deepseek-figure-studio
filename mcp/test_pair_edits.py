"""Regeneration must preserve explicit style deltas, not prior observations."""

from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

import server
from pair_data import compose_pair, PairInputError
from pair_edits import apply_edits, apply_overlay, overlay, snapshot
from pair_review import readback, verify_measurements

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pair_samples import sample


def el(doc, key):
    return next(e for e in doc["elements"] if e["id"] == key)


def presentation(doc, key):
    return el(doc, key)["chart"]["presentation"]


class RegenerationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        sample(self.folder)

    def build(self, recipe="her_raman", previous=None):
        args = dict(recipe=recipe)
        if recipe == "her_raman":
            files = ["her_polarization.csv", "raman_ru_nc.txt"]
        else:
            files = ["kinetics.csv", "dsf.csv"]
            if previous is None:
                args["reference_group"] = "WT"
        sources = [
            server._parse_data_source_with_info(dict(path=str(self.folder / f))) for f in files
        ]
        return compose_pair(server, args, sources, previous_doc=previous)

    def test_dsf_curve_and_legend_are_distinguishable_without_colour(self):
        pair = self.build("kinetics_dsf")
        self.assertEqual(pair.replay_settings["dsf_dash"], 1)
        svg = server._render_svg(pair.doc)
        self.assertEqual(readback(svg, pair.doc)["status"], "pass")
        for change in ("labels", "dash", "colour", "width"):
            root = ET.fromstring(svg)
            group = root.find(".//{*}g[@data-fig-id='plot-b']")
            paths = group.findall(".//{*}path[@data-chart-part='series']")
            samples = group.findall(".//{*}g[@data-legend-pos]/{*}line")
            labels = group.findall(".//{*}text[@data-chart-part='legend']")
            self.assertEqual(len(paths), 2)
            self.assertIsNone(paths[0].get("stroke-dasharray"))
            dash = paths[1].get("stroke-dasharray")
            self.assertTrue(dash)
            self.assertEqual(samples[1].get("stroke-dasharray"), dash)
            if change == "labels":
                labels[0].text, labels[1].text = labels[1].text, labels[0].text
            elif change == "dash":
                del samples[1].attrib["stroke-dasharray"]
            elif change == "colour":
                samples[0].set("stroke", samples[1].get("stroke"))
            else:
                samples[1].set("stroke-width", "0.01")
            result = readback(ET.tostring(root, encoding="unicode"), pair.doc)
            self.assertEqual(result["status"], "issue", change)
            self.assertIn("图例", str(result["issues"]))

    def test_dsf_refresh_keeps_original_and_edited_line_styles(self):
        pair = self.build("kinetics_dsf")
        previous = pair.doc
        plot = presentation(previous, "plot-b")["plot"]
        plot["dashCycle"] = ["dot", "dashdot"]
        refreshed = self.build("kinetics_dsf", previous)
        self.assertEqual(presentation(refreshed.doc, "plot-b")["plot"]["dashCycle"], plot["dashCycle"])
        del plot["dashCycle"]
        del previous["meta"]["pair_style_origin"]["items"]["plot-b"]["plot"]["dashCycle"]
        old = self.build("kinetics_dsf", previous)
        self.assertNotIn("dsf_dash", old.replay_settings)
        self.assertNotIn("dashCycle", presentation(old.doc, "plot-b")["plot"])

    def test_rate_unit_checked_after_reapplying_saved_style(self):
        sources = [
            server._parse_data_source_with_info(dict(path=str(self.folder / name)))
            for name in ("kinetics.csv", "dsf.csv")
        ]
        args = dict(recipe="kinetics_dsf")
        pair = compose_pair(server, dict(args, reference_group="WT", y_label="Rate (mM/s)"), sources)
        style = overlay(pair.doc)
        prior = {"replay": dict(pair.replay_settings, style=style)}
        axes = style["current"]["items"]["plot-a"]["axes"]
        axes["yLabel"] = "Rate (mM/min)"
        with self.assertRaises(PairInputError) as caught:
            compose_pair(server, args, sources, prior=prior)
        self.assertEqual(caught.exception.response["error_code"], "PAIR_UNIT_CONFLICT")
        axes["yLabel"] = "Rate (mmol/L/s)"
        fresh = compose_pair(server, args, sources, prior=prior)
        self.assertEqual(el(fresh.doc, "plot-a")["chart"]["axes"]["yLabel"], axes["yLabel"])
        self.assertEqual(fresh.doc["meta"]["metrics"], pair.doc["meta"]["metrics"])

    def test_changed_raman_peak_and_repeated_refresh(self):
        original = self.build().doc
        peak = el(original, "peak-D")
        peak["transform"]["x"] += 1
        peak["transform"]["y"] -= 0.25
        peak["style"]["fill"] = "#0055BB"
        peak["text"] = "fake old peak"
        plot = el(original, "plot-a")["chart"]
        plot["axes"]["xLabel"] = "Applied potential (V vs. RHE)"
        plot["presentation"]["axes"] = {"x": {"title": {"color": "#A05070", "fontWeight": "bold"}}}
        plot["presentation"]["legend"]["position"] = "inside-br"
        series = plot["presentation"]["series"]["group|series|s:Ru-NC"]
        series.update(stroke="#AC4040", strokeWidthPt=1.6, marker="triangle")
        before = deepcopy(original)
        path = self.folder / "raman_ru_nc.txt"
        rows = path.read_text(encoding="utf8").splitlines()
        rows = ["1370\t1100" if r.startswith("1370\t") else r for r in rows]
        path.write_text("\n".join(rows), encoding="utf8")
        fresh = self.build().doc
        pair = self.build(previous=original)
        self.assertEqual(original, before)
        self.assertTrue(pair.changes["preserved"])
        self.assertIn("D 峰标注", str(pair.changes["warnings"]))
        self.assertNotEqual(original["meta"]["metrics"]["D"], pair.doc["meta"]["metrics"]["D"])
        for doc in [pair.doc, self.build(previous=pair.doc).doc]:
            verify_measurements(doc)
            label = el(doc, "peak-D")
            reference = el(fresh, "peak-D")
            self.assertIn("1370", label["text"])
            self.assertAlmostEqual(label["transform"]["x"], reference["transform"]["x"] + 1)
            self.assertAlmostEqual(label["transform"]["y"], reference["transform"]["y"] - 0.25)
            self.assertEqual(label["style"]["fill"], "#0055BB")
            style = presentation(doc, "plot-a")
            self.assertTrue(style["pair"]["autoLegend"])
            self.assertEqual(style["legend"]["position"], "inside-br")
            self.assertEqual(style["series"]["group|series|s:Ru-NC"], series)
            self.assertEqual(style["axes"], plot["presentation"]["axes"])
            self.assertEqual(el(doc, "plot-a")["chart"]["axes"]["xLabel"], plot["axes"]["xLabel"])
            self.assertEqual(
                presentation(doc, "plot-b")["pair"], presentation(fresh, "plot-b")["pair"]
            )
            self.assertEqual(el(doc, "note-b")["text"], el(fresh, "note-b")["text"])
            self.assertIn("1370", server._render_svg(doc))

    def test_dsf_follows_names_and_new_measurements(self):
        original = self.build("kinetics_dsf").doc
        for plot in ("plot-a", "plot-b"):
            pres = presentation(original, plot)
            pres["series"]["group|series|s:WT"]["stroke"] = "#115577"
            pres["plot"]["lineWidthPt"] = 1.55
        path = self.folder / "dsf.csv"
        lines = path.read_text(encoding="utf8").splitlines()
        body = [row.split(",") for row in lines[1:]]
        path.write_text(
            "Temperature (°C),K142A,WT\n"
            + "\n".join(f"{float(x)+1},{k},{wt}" for x, wt, k in body),
            encoding="utf8",
        )
        fresh = self.build("kinetics_dsf").doc
        record = json.loads(json.dumps(overlay(original)))
        for token in (
            "source_info",
            "table",
            "rows",
            "transitions",
            "delta_tm",
            "input_path",
            "legendSuffix",
        ):
            self.assertNotIn(token, json.dumps(record))
        apply_overlay(record, fresh)
        verify_measurements(fresh)
        right = presentation(fresh, "plot-b")
        wt = next(t for t in right["pair"]["transitions"] if t[3] == "WT")
        self.assertEqual(wt[0], 60)
        self.assertEqual(wt[2], "#115577")
        self.assertIn("60", right["pair"]["legendSuffix"]["WT"])
        self.assertEqual(right["plot"]["lineWidthPt"], 1.55)
        self.assertEqual(fresh["meta"]["metrics"]["delta_tm"], -6.5)
        self.assertEqual(
            server._render_svg(fresh), server._render_svg(self.build("kinetics_dsf", original).doc)
        )

    def test_unedited_sample_does_not_clobber_new_defaults(self):
        old = self.build().doc
        new = deepcopy(old)
        presentation(new, "plot-a")["plot"]["markerSizePt"] = 0
        el(new, "plot-b")["chart"]["axes"]["yMax"] = 900
        self.assertEqual(apply_edits(old, new), {"preserved": [], "warnings": []})
        self.assertEqual(presentation(new, "plot-a")["plot"]["markerSizePt"], 0)
        self.assertEqual(el(new, "plot-b")["chart"]["axes"]["yMax"], 900)

    def test_legacy_and_canvas_change(self):
        old = self.build().doc
        old["meta"].pop("pair_style_origin")
        new = deepcopy(old)
        old["meta"]["history_origin"] = {"doc": deepcopy(old)}
        el(old, "heading-a")["transform"]["x"] += 1
        self.assertIn("左图标题", str(apply_edits(old, new)["preserved"]))
        old["canvas"]["width_mm"] += 5
        new = self.build().doc
        before = snapshot(new)
        self.assertIn("画布", str(apply_edits(old, new)["warnings"]))
        self.assertEqual(snapshot(new), before)
        old["meta"].pop("history_origin")
        self.assertIn("初始样式", str(apply_edits(old, new)["warnings"]))

    def test_external_overlay_not_a_data_patch(self):
        doc = self.build().doc
        record = overlay(doc)
        record["current"]["items"]["plot-b"]["axes"]["yMax"] = 1
        before = deepcopy(doc)
        with self.assertRaises(ValueError):
            apply_overlay(record, doc)
        self.assertEqual(before, doc)
        with self.assertRaises(ValueError):
            apply_edits(doc, self.build("kinetics_dsf").doc)

    def test_chart_translation_follows_peaks_only_once(self):
        previous = self.build().doc
        fresh = deepcopy(previous)
        el(previous, "plot-b")["transform"]["x"] += 0.3
        el(previous, "peak-D")["transform"]["x"] += 0.3
        updated = self.build(previous=previous).doc
        for key in ("plot-b", "peak-D", "peak-G"):
            self.assertAlmostEqual(
                el(updated, key)["transform"]["x"], el(fresh, key)["transform"]["x"] + 0.3
            )
        el(previous, "plot-b")["transform"]["w"] += 1
        pair = self.build(previous=previous)
        self.assertIn("尺寸", str(pair.changes["warnings"]))
        self.assertEqual(snapshot(pair.doc), snapshot(fresh))

    def test_changed_axis_title_still_uses_unit_checks(self):
        old = self.build().doc
        el(old, "plot-b")["chart"]["axes"]["xLabel"] = "Wavelength (nm)"
        with self.assertRaises(PairInputError):
            self.build(previous=old)


if __name__ == "__main__":
    unittest.main()
