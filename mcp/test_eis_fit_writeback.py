import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "mcp"))
sys.path.insert(0, str(ROOT / "mcp" / "py"))

import server
from fitting import eis as EIS


class EISWritebackTests(unittest.TestCase):
    def test_fit_line_is_written_over_dense_frequency_range(self):
        circuit = "R0-p(R1,CPE1)"
        params = {"R0": 10, "R1": 100, "CPE1_Q": 1e-5, "CPE1_n": 0.9}
        frequency = np.geomspace(1e-2, 1e5, 60)
        impedance = EIS.impedance(circuit, params, frequency)
        columns = ["freq/Hz", "Re(Z)/Ohm", "-Im(Z)/Ohm"]
        rows = [[float(f), float(z.real), float(-z.imag)]
                for f, z in zip(frequency, impedance)]
        base = server.tool_figure_create({"title": "EIS writeback test"})["doc"]
        made = server.tool_figure_create_chart({
            "doc": base, "chart_type": "scatter",
            "data": {"inline": {"columns": columns, "rows": rows}},
            "mapping": {"x": columns[1], "y": columns[2]}})
        chart = next(el for el in made["doc"]["elements"] if el["type"] == "chart")
        source_sha = "a" * 64
        chart["chart"]["data"]["raw_source_sha256"] = source_sha
        chart["chart"]["data"]["source_info"]["sha256"] = source_sha
        doc = server.tool_figure_apply_edits({"doc": made["doc"], "ops": [{
            "op": "set_chart_properties", "targets": [chart["id"]],
            "properties": {"characterization": {"technique": "EIS Nyquist"}}}]})["doc"]
        written = server.tool_figure_fit_eis({
            "doc": doc, "chart_id": chart["id"], "f_column": columns[0],
            "re_column": columns[1], "im_column": columns[2],
            "circuit": circuit, "approved": True})
        fitted = next(el for el in written["doc"]["elements"]
                      if el["id"] == chart["id"])["chart"]
        inline = fitted["data"]["inline"]
        self.assertEqual(len(inline["rows"]), len(rows) + 300)
        self.assertEqual(inline["columns"][-2:], list(server.EIS_FIT_COLUMNS))
        dense = inline["rows"][-300:]
        self.assertTrue(all(row[-2] is not None and row[-1] is not None for row in dense))
        self.assertAlmostEqual(
            dense[0][-2], written["result"]["Z_fit_dense"]["real"][0])
        self.assertEqual(fitted["characterization"]["curves"][0]["role"], "fit")


if __name__ == "__main__":
    unittest.main()
