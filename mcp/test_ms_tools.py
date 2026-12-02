import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_schematic_mcp import MCP


class MSToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="ms-tools-")
        with patch.dict(os.environ, {"FIGURE_DATA_DIR": cls.temp.name}):
            cls.mcp = MCP()

    @classmethod
    def tearDownClass(cls):
        cls.mcp.close()
        cls.temp.cleanup()

    def test_whitelist_bad_body_missing_cache_and_invalid_parameters(self):
        for args in ({"route": "../chem/mass", "body": {}}, {"route": "gcms/composition", "body": []},
                     {"route": "gcms/composition", "body": {"runs": []}},
                     {"route": "gcms/spectrum", "body": {"sha256": "a" * 64, "rt_min": 1, "confirmed": True}}):
            r = self.mcp.call("figure_ms_analyze", args, succeed=False)
            self.assertFalse(r["ok"])
            self.assertTrue(r["error"])

    def test_registered_route_result_and_canvas_export(self):
        result = self.mcp.call("figure_ms_analyze", {"route": "gcms/composition", "body": {"runs": [
            {"run_label": "A", "condition": 300, "peaks": [{"area": 3, "category": "X"}, {"area": 1, "category": "Y"}]}]}})["result"]
        doc = self.mcp.call("figure_create", {"width_mm": 160, "height_mm": 110})["doc"]
        for template, payload in (("tpl-ms-stick", {"query_peaks": [[43, 30], [57, 50], [94, 100]]}),
                                  ("tpl-gcms-class-composition", result)):
            built = self.mcp.call("figure_ms_figure", {"doc": doc, "template_id": template, "result": payload})
            charts = [e for e in built["doc"]["elements"] if e["type"] == "chart"]
            self.assertEqual(len(charts), 1)
            svg = self.mcp.call("figure_render", {"doc": built["doc"], "format": "svg"})["svg"]
            self.assertIn('data-render="ms-', svg)
            path = str(Path(self.temp.name) / (template + ".svg"))
            self.mcp.call("figure_export", {"doc": built["doc"], "format": "svg", "out_path": path})
            self.assertIn('data-render="ms-', Path(path).read_text("utf-8"))

    def test_tic_result_transform_and_mirror(self):
        doc = self.mcp.call("figure_create", {"width_mm": 160, "height_mm": 110})["doc"]
        built = self.mcp.call("figure_ms_figure", {"doc": doc, "template_id": "tpl-gcms-tic-overlay", "result": {"traces": [
            {"run_label": "A", "chart": {"columns": ["rt_min", "raw"], "rows": [[1, 5], [2, 10]]}},
            {"run_label": "B", "chart": {"columns": ["rt_min", "raw"], "rows": [[1, 4], [2, 8]]}}]},
            "parameters": {"offset_fraction": .5}})
        svg = self.mcp.call("figure_render", {"doc": built["doc"], "format": "svg"})["svg"]
        self.assertIn('data-ms-offset="5"', svg)
        built = self.mcp.call("figure_ms_figure", {"doc": doc, "template_id": "tpl-ms-stick", "result": {"query_peaks": [[43, 30], [94, 100]]},
            "parameters": {"top_n": 0, "mirror_query_peaks": [[43, 50], [94, 20]]}})
        svg = self.mcp.call("figure_render", {"doc": built["doc"], "format": "svg"})["svg"]
        self.assertIn('data-abundance="-100"', svg)
        self.assertNotIn('data-ms-peak-label="true"', svg)

    def test_composition_figure_default_merges_only_for_presentation(self):
        result = self.mcp.call("figure_ms_analyze", {"route":"gcms/composition","body":{"runs":[
            {"run_label":"A","condition":300,"peaks":[
                {"area":97,"category":"主类"},{"area":1,"category":"微量甲"},{"area":2,"category":"未归类"}]},
            {"run_label":"B","condition":320,"peaks":[
                {"area":98,"category":"主类"},{"area":1,"category":"微量甲"},{"area":1,"category":"未归类"}]},
        ]}})["result"]
        self.assertIn("微量甲", result["categories"])
        doc = self.mcp.call("figure_create", {"width_mm":160,"height_mm":110})["doc"]
        built = self.mcp.call("figure_ms_figure", {
            "doc":doc,"template_id":"tpl-gcms-class-composition","result":result,
        })
        chart = next(e["chart"] for e in built["doc"]["elements"] if e["type"] == "chart")
        label = "其他（各条件均 <2%）"
        rows = chart["data"]["inline"]["rows"]
        self.assertTrue(any(row[2] == label for row in rows))
        self.assertFalse(any(row[2] == "微量甲" for row in rows))
        self.assertEqual(chart["data"]["source_info"]["ms_figure"]["merge_below_pct"], 2)
        self.assertIn("微量甲", " ".join(built["warnings"]))

    def test_figure_rejects_invalid_input(self):
        doc = self.mcp.call("figure_create", {})["doc"]
        for patch_args in ({"template_id": "tpl-line"}, {"parameters": {"top_n": -1}}, {"result": {"query_peaks": [[43, -1]]}}):
            args = {"doc": doc, "template_id": "tpl-ms-stick", "result": {"query_peaks": [[43, 10]]}, **patch_args}
            self.assertFalse(self.mcp.call("figure_ms_figure", args, succeed=False)["ok"])

    def test_ms_document_preserves_unsupported_export_failure(self):
        import copy
        doc = self.mcp.call("figure_create", {"width_mm": 160, "height_mm": 110})["doc"]
        doc = self.mcp.call("figure_ms_figure", {"doc": doc, "template_id": "tpl-ms-stick",
            "result": {"query_peaks": [[43, 10], [94, 20]]}})["doc"]
        broken = copy.deepcopy(doc["elements"][0])
        broken["id"] = "broken-chart"
        broken["chart"]["chartType"] = "treemap"
        broken["chart"].pop("characterization")
        doc["elements"].append(broken)
        path = str(Path(self.temp.name) / "must-not-exist.svg")
        r = self.mcp.call("figure_export", {"doc": doc, "format": "svg", "out_path": path}, succeed=False)
        self.assertFalse(r["ok"])
        self.assertFalse(Path(path).exists())


if __name__ == "__main__":
    unittest.main()
