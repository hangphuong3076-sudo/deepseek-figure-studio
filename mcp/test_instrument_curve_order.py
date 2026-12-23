"""Public instrument fixtures: preserve measured trajectories in a plain line chart."""

import csv
from hashlib import sha256
import json
from pathlib import Path
import re
import tempfile
import unittest
import xml.etree.ElementTree as ET

import server


FIXTURES = Path(__file__).resolve().parent / "fixtures" / "instruments"
# See fixtures/instruments/{README,SOURCES-echem_bet_uv}.md for provenance.
CHI = "chi_cv_ecat_mit.txt"
LSV = "autolab_nova_ascii_theher_lsv.txt"


def coordinates(series):
    """Project raw coordinates to the exported plot's own pixel space."""

    def projector(axis):
        lo, hi, first, last = map(float, series.get("data-" + axis + "-scale").split())
        return lambda v: first + (v - lo) * (last - first) / (hi - lo)

    return projector("x"), projector("y")


class InstrumentCurveOrder(unittest.TestCase):
    def tool(self, name, **args):
        response = server._handle_tools_call({"name": name, "arguments": args})
        result = json.loads(response["content"][0]["text"])
        self.assertFalse(response["isError"], result.get("error"))
        return result

    def export(self, table, x, y, expected):
        doc = self.tool("figure_create", width_mm=183, height_mm=180, dpi=300)["doc"]
        doc = self.tool(
            "figure_create_chart",
            doc=doc,
            data={"inline": table},
            chart_type="line",
            mapping={"x": x, "y": y},
        )["doc"]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "curve.svg"
            self.tool("figure_export", doc=doc, format="svg", out_path=str(path))
            root = ET.parse(path).getroot()

        for key, name in (("x", x), ("y", y)):
            title = root.find(f".//{{*}}text[@data-chart-part='axis-title-{key}']")
            self.assertIsNotNone(title)
            self.assertEqual("".join(title.itertext()), name)
        lines = root.findall(".//{*}path[@data-chart-part='series']")
        self.assertEqual(len(lines), 1)
        series = lines[0]
        sx, sy = coordinates(series)
        pairs = re.findall(r"[ML]\s*([-\d.]+)\s+([-\d.]+)", series.get("d"))
        self.assertEqual(len(pairs), len(expected))
        for row, ((px, py), (raw_x, raw_y)) in enumerate(zip(pairs, expected), 1):
            # The SVG rounds to 0.01 px. Check both axes, including sweep reversals.
            self.assertAlmostEqual(float(px), sx(raw_x), delta=0.03, msg=f"x at row {row}")
            self.assertAlmostEqual(float(py), sy(raw_y), delta=0.03, msg=f"y at row {row}")
        return doc

    def check_fixture(self, filename, delimiter, header, x, y, count):
        path = FIXTURES / filename
        raw = path.read_bytes()
        # Derive expected coordinates from the raw instrument text, independently
        # of the importer, the chart's inline table and renderer point metadata.
        lines = raw.decode("utf-8-sig").splitlines()
        start = lines.index(header) + 1
        columns = [v.strip() for v in header.split(delimiter)]
        rows = [list(map(float, r)) for r in csv.reader(lines[start:], delimiter=delimiter) if r]
        self.assertEqual(len(rows), count)
        table = self.tool("figure_open_instrument", path=str(path))["table"]
        self.assertEqual(table["columns"], columns)
        self.assertEqual(table["rows"], rows)
        digest = sha256(raw).hexdigest()
        self.assertEqual(table["source_info"]["sha256"], digest)
        doc = self.export(table, columns[x], columns[y], [(r[x], r[y]) for r in rows])
        chart = next(el["chart"] for el in doc["elements"] if el["type"] == "chart")
        self.assertEqual(chart["data"]["inline"]["rows"], rows)
        self.assertEqual(chart["data"]["source_info"]["sha256"], digest)
        self.assertEqual(table["source_info"]["line_order"], "input")
        self.assertEqual(chart["presentation"]["plot"]["lineOrder"], "input")

        # A round trip through the JS renderer can spell ±0.0 as 0. That is
        # representation only, but a real change to one current must be detected.
        report = self.tool("figure_lineage", doc=doc)
        comparison = report["charts"][0]["value_comparison"]
        self.assertEqual(comparison["status"], "match")
        self.assertIs(comparison["value_matches_import"], True)
        chart["data"]["inline"]["rows"][0][y] += 0.000001
        changed = self.tool("figure_lineage", doc=doc)
        comparison = changed["charts"][0]["value_comparison"]
        self.assertEqual(comparison["status"], "mismatch")
        self.assertIs(comparison["value_matches_import"], False)
        self.assertIn("IMPORTED_VALUES_CHANGED", {issue["code"] for issue in changed["issues"]})

    @unittest.skipUnless((FIXTURES / CHI).is_file(), "CHI public fixture absent")
    def test_chi_cyclic_voltammetry_outward_and_return_sweeps(self):
        self.check_fixture(CHI, ",", "Potential/V, Current/A", 0, 1, 4400)

    @unittest.skipUnless((FIXTURES / LSV).is_file(), "Autolab public fixture absent")
    def test_theher_lsv_current_in_amperes_potential_in_volts(self):
        self.check_fixture(LSV, "\t", "WE(1).Current (A)\tWE(1).Potential (V)", 1, 0, 185)

    def test_plain_noninstrument_line_still_sorts_by_x(self):
        rows = [[3, 21], [1, 0], [2, 5]]
        self.export({"columns": ["x", "y"], "rows": rows}, "x", "y", sorted(rows))


if __name__ == "__main__":
    unittest.main()
