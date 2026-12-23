"""Audit actual labels and marks in the rendered scientific pairs."""

from copy import deepcopy
import csv
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

import server
from pair_data import compose_pair
from pair_review import readback

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pair_samples import sample


class PairTicks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        sample(folder)
        cls.pairs = {}
        for recipe, files in (
            ("kinetics_dsf", ["kinetics.csv", "dsf.csv"]),
            ("her_raman", ["her_polarization.csv", "raman_ru_nc.txt"]),
        ):
            options = dict(recipe=recipe)
            if recipe == "kinetics_dsf":
                options["reference_group"] = "WT"
            sources = [server._parse_data_source_with_info(dict(path=str(folder / f))) for f in files]
            doc = compose_pair(server, options, sources).doc
            cls.pairs[recipe] = (doc, server._render_svg(doc))

    def test_actual_pair_ticks_and_wrong_values(self):
        for recipe, (doc, svg) in self.pairs.items():
            result = readback(svg, doc)
            self.assertEqual(result["status"], "pass", result)
            if recipe == "her_raman":
                self.assertIn("−0.30", svg)
            for panel in ("plot-a", "plot-b"):
                for axis in "xy":
                    with self.subTest(recipe=recipe, panel=panel, axis=axis):
                        root = ET.fromstring(svg)
                        plot = root.find(f".//*[@data-fig-id='{panel}']")
                        ticks = plot.findall(f".//{{*}}text[@data-chart-part='axis-tick-{axis}']")
                        if recipe == "kinetics_dsf" and panel == "plot-a" and axis == "x":
                            self.assertEqual(ticks[-1].text, "10")
                        ticks[-1].text = "90"
                        result = readback(ET.tostring(root), doc)
                        self.assertEqual(result["status"], "issue", result)
                        self.assertIn(panel + " " + axis + " 轴刻度", str(result["issues"]))

    def test_moved_marks_or_labels_missing_nonfinite_and_duplicates(self):
        doc, svg = self.pairs["kinetics_dsf"]
        for axis in "xy":
            for fault in ("label", "cross", "mark", "missing", "one", "duplicate", "NaN", "1e999", "transform"):
                with self.subTest(axis=axis, fault=fault):
                    root = ET.fromstring(svg)
                    group = root.find(".//*[@data-fig-id='plot-a']/{*}g")
                    ticks = group.findall(f"{{*}}text[@data-chart-part='axis-tick-{axis}']")
                    tick = ticks[1]
                    if fault == "label":
                        tick.set(axis, str(float(tick.get(axis)) + 5))
                    elif fault == "cross":
                        tick.set("y" if axis == "x" else "x", "0")
                    elif fault == "mark":
                        line = group[list(group).index(tick) - 1]
                        line.set(axis + "1", "0")
                    elif fault == "missing":
                        for node in ticks:
                            group.remove(node)
                    elif fault == "one":
                        group.remove(tick)
                    elif fault == "transform":
                        tick.set("transform", "translate(30 50)")
                    else:
                        tick.text = ticks[0].text if fault == "duplicate" else fault
                    self.assertEqual(readback(ET.tostring(root), doc)["status"], "issue")

    def test_valid_numeric_formats_and_tick_styling(self):
        original, _ = self.pairs["kinetics_dsf"]
        for multiplier in (1, 1e8, 1e-8):
            for length in (0, 3):
                with self.subTest(multiplier=multiplier, length=length):
                    doc = deepcopy(original)
                    plot = next(e for e in doc["elements"] if e["id"] == "plot-a")
                    chart = plot["chart"]
                    for row in chart["data"]["inline"]["rows"]:
                        row[0] *= multiplier
                    plot["style"]["fontSizePt"] = 8
                    pres = chart["presentation"]
                    pres["axes"] = dict(y=dict(tick=dict(fontSizePt=9)))
                    pres["plot"].update(tickLengthPt=length, mirrorTicks=True, minorTicks=True)
                    result = readback(server._render_svg(doc), doc)
                    self.assertEqual(result["status"], "pass", result)

    def test_outward_ticks_gridlines_and_hidden_axis(self):
        doc = deepcopy(self.pairs["her_raman"][0])
        chart = next(e for e in doc["elements"] if e["id"] == "plot-a")["chart"]
        chart["axes"]["gridlines"] = True
        pres = chart["presentation"]
        pres["plot"].update(tickDirection="out", frame="open")
        pres["axes"] = dict(x=dict(tick=dict(hidden=True)))
        svg = server._render_svg(doc)
        result = readback(svg, doc)
        self.assertEqual(result["status"], "pass", result)
        del pres["axes"]
        self.assertEqual(readback(svg, doc)["status"], "issue")

    def test_tiny_nonzero_potentials_do_not_collapse_to_zero(self):
        doc = deepcopy(self.pairs["her_raman"][0])
        chart = next(e for e in doc["elements"] if e["id"] == "plot-a")["chart"]
        for row in chart["data"]["inline"]["rows"]:
            row[0] *= 1e-10
        svg = server._render_svg(doc)
        root = ET.fromstring(svg)
        ticks = root.findall(".//*[@data-fig-id='plot-a']//*[@data-chart-part='axis-tick-x']")
        self.assertTrue(any(float(t.text.replace("−", "-")) < 0 for t in ticks))
        result = readback(svg, doc)
        self.assertEqual(result["status"], "pass", result)

    def test_preview_skips_csv_encoding_but_still_checks_points_and_ticks(self):
        doc, svg = self.pairs["kinetics_dsf"]
        wrong = svg.replace('data-chart-part="axis-tick-x">10<', 'data-chart-part="axis-tick-x">90<', 1)
        with patch("pair_review.csv.writer", side_effect=AssertionError("unexpected CSV in preview")):
            preview = readback(wrong, doc)
        self.assertEqual(preview["status"], "issue", preview)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "points.csv"
            self.assertEqual(readback(wrong, doc, path), preview)
            with path.open(encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), preview["points"])
            self.assertTrue(all(row["match"] == "True" for row in rows))
