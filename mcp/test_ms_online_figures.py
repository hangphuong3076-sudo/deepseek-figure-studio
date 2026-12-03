"""Regression boundaries for shared mapping/formatting and HRMS source consumption."""
import copy
import json
import os
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from test_schematic_mcp import MCP
from test_templates_r7 import PRELUDE, node_json


def tick_labels(svg, axis="y"):
    return [t.text for t in ET.fromstring(svg).iter()
            if t.get("data-chart-part") == "axis-tick-" + axis]


class SharedNumberTests(unittest.TestCase):
    def render(self, low, high):
        return node_json(PRELUDE + """
const rows=[[0,%s],[1,%s]], el=FigData.makeChartElement(
  {columns:['x','signal'],rows}, {chart_type:'line',mapping:{x:'x',y:'signal'}});
el.chart.axes={yMin:%s,yMax:%s};
console.log(JSON.stringify(FigData.renderChartSVG(el.chart,{width_mm:160,height_mm:100,dpi:150})));
""" % (low, high, low, high))

    def test_small_signed_and_subpicounit_ticks_retain_distinct_values(self):
        for low, high in ((1e-9, 1e-7), (-1e-7, -1e-9), (-1e-8, 1e-8),
                          (1e-14, 1e-12), (-1e-12, -1e-14), (1e-6, 1.4e-6),
                          (10000001, 10000005)):
            with self.subTest(low=low, high=high):
                labels = tick_labels(self.render(low, high))
                self.assertGreaterEqual(len(labels), 3)
                self.assertEqual(len(labels), len(set(labels)), labels)
                values = list(map(float, labels))
                self.assertEqual(values, sorted(values))
                self.assertTrue(all(low - abs(low)*1e-12 <= v <= high + abs(high)*1e-12
                                    for v in values), labels)

    def test_existing_correct_tick_text_is_unchanged(self):
        for low, high, expected in ((0, 1, ['0', '0.2', '0.4', '0.6', '0.8', '1']),
                                    (-1, 1, ['-1', '-0.5', '0', '0.5', '1']),
                                    (0, 1e8, ['0', '2.00e7', '4.00e7', '6.00e7', '8.00e7', '1.00e8']),
                                    (0, 2.5e7, ['0', '5.00e6', '1.00e7', '1.50e7', '2.00e7', '2.50e7']),
                                    (0, 2.5e6, ['0', '5.00e5', '1.00e6', '1.50e6', '2.00e6', '2.50e6']),
                                    (0, 1e-5, ['0', '0.000002', '0.000004', '0.000006', '0.000008', '0.00001'])):
            with self.subTest(low=low, high=high):
                self.assertEqual(tick_labels(self.render(low, high)), expected)

    def test_explicit_mapping_suppresses_false_fallback_warning(self):
        out = node_json(PRELUDE + """
const data = {columns: ['保留时间', '总离子强度', '备用列'], rows: [[1, 100, 2], [2, 200, 4]]};
const autoBuilt = FigPresets.templateFromStats('tpl-line', data, {});
const explicitBuilt = FigPresets.templateFromStats('tpl-line', data, {mapping: {x: '保留时间', y: '备用列'}});
console.log(JSON.stringify({autoWarnings: autoBuilt.warnings, explicitWarnings: explicitBuilt.warnings, y: explicitBuilt.chart.mapping.y}));
""")
        self.assertTrue(any("没有找到名字明确对应的列" in w for w in out["autoWarnings"]))
        self.assertEqual(out["explicitWarnings"], [])
        self.assertEqual(out["y"], "备用列")

    def test_small_numeric_x_and_y_axes_across_renderers(self):
        for chart_type in ("line", "area", "scatter", "marginal", "pca"):
            with self.subTest(chart_type=chart_type):
                svg = node_json(PRELUDE + """
const el=FigData.makeChartElement({columns:['x','signal'],rows:[[1e-6,-1.4e-6],[1.2e-6,-1.2e-6],[1.4e-6,-1e-6]]},
  {chart_type:%s,mapping:{x:'x',y:'signal'}});
el.chart.axes={xMin:1e-6,xMax:1.4e-6,yMin:-1.4e-6,yMax:-1e-6};
console.log(JSON.stringify(FigData.renderChartSVG(el.chart,{width_mm:160,height_mm:100,dpi:150})));
""" % json.dumps(chart_type))
                for axis in ("x", "y"):
                    labels = tick_labels(svg, axis)
                    self.assertGreaterEqual(len(labels), 2)
                    self.assertEqual(len(labels), len(set(labels)), labels)


class MSOnlineFigureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="ms-online-figures-")
        with patch.dict(os.environ, {"FIGURE_DATA_DIR": cls.temp.name}):
            cls.mcp = MCP()

    @classmethod
    def tearDownClass(cls):
        cls.mcp.close()
        cls.temp.cleanup()

    def doc(self):
        return self.mcp.call("figure_create", {"width_mm": 183, "height_mm": 150})["doc"]

    def test_numeric_time_and_sequence_precede_categorical_fallback(self):
        for name in ("Time (s)", "Sequence", "序号", "x"):
            with self.subTest(column=name):
                table = {"columns": ["Signal", name], "rows": [[3, 0], [5, 1], [4, 2]]}
                if name != "x":
                    table["columns"].append("Unrelated category")
                    table["rows"] = [r + ['A'] for r in table["rows"]]
                built = self.mcp.call("figure_create_chart", {"doc": self.doc(), "template_id": "tpl-line",
                                                            "data": {"inline": table}})
                chart = next(e["chart"] for e in built["doc"]["elements"] if e["type"] == "chart")
                # Generic unnamed numeric columns still follow their declared order.
                self.assertEqual(chart["mapping"], {"x": name if name != "x" else "Signal",
                                                    "y": "Signal" if name != "x" else "x"})
                self.mcp.call("figure_render", {"doc": built["doc"], "format": "svg"})

    def test_missing_required_mapping_is_an_error_before_document_change(self):
        doc = self.doc()
        before = copy.deepcopy(doc)
        result = self.mcp.call("figure_create_chart", {"doc": doc, "template_id": "tpl-line",
            "data": {"inline": {"columns": ["Time (s)"], "rows": [[0], [1]]}}}, succeed=False)
        self.assertFalse(result["ok"])
        self.assertIn("缺少必需映射", result["error"])
        self.assertIn("mapping.y", result["error"])
        self.assertNotIn("mapping.x", result["error"])
        self.assertEqual(doc, before)

    def test_hrms_source_record_is_preserved_with_file_sha_and_rt_in_caption(self):
        source = {"kind": "cache", "file_name": "DEMO.mzML", "sha256": "a" * 64,
                  "scan_indices": [2], "rt_window": None, "rt_min": 1.25,
                  "request": {"sha256": "a" * 64, "scan_index": 2}}
        for nested in (False, True, "outer_source"):
            for language in ("zh", "en"):
                with self.subTest(nested=nested, language=language):
                    result = {"peaks": [{"mz": 100.125, "intensity": 10}], "source": source}
                    if nested == "outer_source":
                        result = {"spectrum": {"peaks": result["peaks"]}, "source": source}
                    elif nested:
                        result = {"spectrum": result}
                    built = self.mcp.call("figure_ms_figure", {"doc": self.doc(), "template_id": "tpl-ms-stick",
                        "result": result, "parameters": {"language": language, "run_label": "User label"}})
                    info = built["doc"]["elements"][0]["chart"]["data"]["source_info"]
                    self.assertEqual(info["source"], source)
                    self.assertEqual(info["ms_figure"]["rt_min"], 1.25)
                    svg = self.mcp.call("figure_render", {"doc": built["doc"], "format": "svg"})["svg"]
                    caption = ''.join(t.text or '' for t in ET.fromstring(svg).iter() if t.get("data-ms-caption"))
                    for text in ("DEMO.mzML", source["sha256"], "RT 1.25", "User label"):
                        self.assertIn(text, caption)

    def test_rt_window_and_inline_source_are_retained_without_inventing_sha(self):
        for source in ({"kind": "cache", "sha256": "b" * 64, "scan_indices": [0, 1],
                        "rt_window": [1, 2], "rt_min": None, "request": {"rt_window": [1, 2]}},
                       {"kind": "inline", "scan_indices": [], "rt_window": None, "rt_min": None,
                        "request": {"mz": [100.125], "intensity": [10]}}):
            with self.subTest(kind=source["kind"]):
                built = self.mcp.call("figure_ms_figure", {"doc": self.doc(), "template_id": "tpl-ms-stick",
                    "result": {"mz": [100.125], "intensity": [10], "source": source}})
                info = built["doc"]["elements"][0]["chart"]["data"]["source_info"]
                self.assertEqual(info["source"], source)
                svg = self.mcp.call("figure_render", {"doc": built["doc"], "format": "svg"})["svg"]
                if source["kind"] == "inline":
                    self.assertNotIn('"sha256":', json.dumps(info))
                    self.assertIn("inline", svg)
                else:
                    self.assertIn("RT window: 1–2 min", svg)


if __name__ == "__main__":
    unittest.main()
