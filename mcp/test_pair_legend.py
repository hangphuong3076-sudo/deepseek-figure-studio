"""Pair-specific geometry and compatibility tests using the production bridge."""

from pathlib import Path
import sys
import tempfile
import unittest
from xml.etree import ElementTree as ET

import server
from pair_review import inspect_svg

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pair_samples import sample


def document(series, *, preferred="inside-tl", errors=False, marker="none", raman=False):
    doc = server.tool_figure_create(dict(width_mm=92, height_mm=86, dpi=300))["doc"]
    labels = ["x", "value", "series"] + (["sd"] if errors else [])
    rows = [[x, y, name, *sd] for name, points in series.items() for x, y, *sd in points]
    mapping = dict(x="x", y="value")
    if not raman:
        mapping["group"] = "series"
    if errors:
        mapping["error"] = "sd"
    el = server.bcall(
        "data.make_chart_element",
        data=dict(columns=labels, rows=rows),
        chart_type="line" if raman else "line_multi",
        mapping=mapping,
        transform=dict(x=0, y=8, w=90, h=78),
    )
    doc["elements"] = [el]
    el["style"] = dict(fontFamily="DejaVu Sans", fontSizePt=7)
    spec = el["chart"]
    spec["axes"].update(xMin=0, xMax=100, yMin=0, yMax=100, xLabel="X", yLabel="Y")
    keys = ["series|value|s:value"] if raman else ["group|series|s:" + name for name in series]
    spec["presentation"] = dict(
        legend=dict(position="inside-best"),
        plot=dict(lineWidthPt=1.15, markerSizePt=3.5, errorStyle="bars"),
        series={k: dict(stroke="#0C748F", marker=marker) for k in keys},
        pair=dict(padding=[14, 1, 3, 11], autoLegend=True, preferredLegend=preferred),
    )
    if errors:
        spec["statistics"] = dict(
            center="mean",
            spread="SD",
            uncertainty_source="column",
            uncertainty_column="sd",
            n=3,
            n_definition="replicates",
        )
    if raman:
        spec["presentation"]["pair"].update(
            rawLabel="Raw ID/IG = 0.8123",
            baseline=dict(intercept=12, slope=0, windows=[[0, 10], [90, 100]]),
            limits=[0, 100],
            peaks=[[32, 85], [64, 78]],
        )
    return doc, spec["presentation"]


def position(svg):
    return ET.fromstring(svg).find(".//{*}g[@data-legend-pos]").get("data-legend-pos")


class PairLegendTests(unittest.TestCase):
    def test_reference_examples_keep_preferred_corners(self):
        with tempfile.TemporaryDirectory() as workspace:
            folder = Path(workspace)
            sample(folder)
            for case, left, right, corners in (
                ("kinetics_dsf", "kinetics.csv", "dsf.csv", ["inside-tl", "inside-tl"]),
                (
                    "her_raman",
                    "her_polarization.csv",
                    "raman_ru_nc.txt",
                    ["inside-br", "inside-tl"],
                ),
            ):
                args = dict(
                    recipe=case,
                    left_path=str(folder / left),
                    right_path=str(folder / right),
                    output_directory=str(folder / case),
                )
                if case == "kinetics_dsf":
                    args["reference_group"] = "WT"
                result = server.tool_figure_data_pair(args)
                self.assertTrue(result["ok"], result)
                root = ET.parse(folder / case / "figure.svg")
                self.assertEqual(
                    [
                        el.get("data-legend-pos")
                        for el in root.findall(".//{*}g[@data-legend-pos]")
                    ],
                    corners,
                )

    def test_preference_and_override(self):
        doc, pr = document(
            {"A": [[2, 95], [98, 95]], "B": [[2, 45], [98, 45]]}, preferred="inside-br"
        )
        self.assertEqual(position(server._render_svg(doc)), "inside-br")
        pr["pair"]["preferredLegend"] = "inside-tl"
        self.assertEqual(position(server._render_svg(doc)), "inside-bl")
        pr["legend"]["position"] = "inside-tr"
        self.assertEqual(position(server._render_svg(doc)), "inside-tr")
        pr["pair"].pop("autoLegend")
        old = server._render_svg(doc)
        pr["pair"].pop("preferredLegend")
        self.assertEqual(server._render_svg(doc), old)

    def test_error_bar_and_marker_edges(self):
        doc, pr = document(
            {"A": [[5, 65, 0], [95, 65, 0]], "B": [[5, 45, 0], [95, 45, 0]]}, errors=True
        )
        self.assertEqual(position(server._render_svg(doc)), "inside-tl")
        doc["elements"][0]["chart"]["data"]["inline"]["rows"][0][3] = 30
        self.assertEqual(position(server._render_svg(doc)), "inside-tr")
        doc, pr = document({"A": [[4, 84], [96, 60]], "B": [[4, 40], [96, 30]]}, marker="circle")
        self.assertEqual(position(server._render_svg(doc)), "inside-tl")
        pr["plot"]["markerSizePt"] = 12
        self.assertEqual(position(server._render_svg(doc)), "inside-tr")

    def test_top_strip_and_too_long(self):
        doc, _ = document({"Sample A": [[1, 95], [99, 95]], "Sample B": [[1, 5], [99, 5]]})
        svg = server._render_svg(doc)
        self.assertEqual(position(svg), "top")
        self.assertEqual(inspect_svg(svg, doc)["status"], "pass")
        self.assertEqual(server._render_svg(doc), svg)
        doc, _ = document(
            {f"S{i} sample run": [[1, 95 - i * 30], [99, 95 - i * 30]] for i in range(4)}
        )
        svg = server._render_svg(doc)
        labels = ET.fromstring(svg).findall(".//{*}text[@data-chart-part='legend']")
        self.assertEqual(len(labels), 4)
        self.assertEqual(len({el.get("y") for el in labels}), 2)
        self.assertEqual(inspect_svg(svg, doc)["status"], "pass")
        doc, _ = document({"W" * 70: [[1, 45], [99, 45]], "B": [[1, 30], [99, 30]]})
        with self.assertRaisesRegex(server.BridgeCallError, "PAIR_LEGEND_NO_SPACE"):
            server._render_svg(doc)

    def test_raman_colour_and_peak_clearance(self):
        doc, pr = document(
            {"signal": [[1, 15], [32, 85], [48, 20], [64, 78], [99, 14]]}, raman=True
        )
        svg = server._render_svg(doc)
        self.assertEqual(position(svg), "inside-tr")
        self.assertEqual(inspect_svg(svg, doc)["status"], "pass")
        root = ET.fromstring(svg)
        labels = root.findall(".//{*}text[@data-chart-part='guide-label']")
        self.assertEqual([k.text for k in labels], ["Raw ID/IG = 0.8123", "Linear baseline"])
        pr["series"]["series|value|s:value"].update(stroke="#B24480", strokeWidthPt=2.5)
        root = ET.fromstring(server._render_svg(doc))
        swatch = root.find(".//{*}g[@data-legend-pos]/{*}line")
        path = root.find(".//{*}path[@data-chart-part='series']")
        self.assertEqual(path.get("stroke"), "#B24480")
        for attr in ("stroke", "stroke-width"):
            self.assertEqual(swatch.get(attr), path.get(attr))

    def test_tm_guides_follow_series_stroke(self):
        doc, pr = document(
            {"A": [[2, 15], [30, 55], [98, 75]], "B": [[2, 22], [60, 45], [98, 68]]}
        )
        pr["pair"]["transitions"] = [[30, 55, "#BECAFE", "A"], [60, 45, "#BADFED", "B"]]
        pr["series"]["group|series|s:A"]["stroke"] = "#B24480"
        root = ET.fromstring(server._render_svg(doc))
        guides = root.findall(".//{*}line[@data-chart-part='tm-guide']")
        self.assertEqual([g.get("stroke") for g in guides], ["#B24480", "#0C748F"])


if __name__ == "__main__":
    unittest.main()
