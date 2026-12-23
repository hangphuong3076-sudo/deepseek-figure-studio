"""A new data chart should use the document's page, including in the exported SVG."""

import copy
import re
import unittest
from xml.etree import ElementTree

import server


TABLE = {"columns": ["x", "y"], "rows": [[n, n] for n in range(1, 6)]}


class ChartCanvasFit(unittest.TestCase):
    def create(self, doc, **options):
        return server.tool_figure_create_chart(dict(
            doc=doc, data={"inline": copy.deepcopy(TABLE)}, mapping={"x": "x", "y": "y"},
            **options))["doc"]

    def assert_visible(self, doc):
        root = ElementTree.fromstring(server._render_svg(doc))
        _, _, width, height = map(float, root.get("viewBox").split())
        for element in doc["elements"]:
            box = element["transform"]
            self.assertTrue(0 <= box["x"] < box["x"] + box["w"] <= width, box)
            self.assertTrue(0 <= box["y"] < box["y"] + box["h"] <= height, box)
        chart = next(el for el in doc["elements"] if el["type"] == "chart")
        self.assertEqual(chart["chart"]["data"]["inline"], TABLE)
        group = root.find(".//*[@data-fig-id='%s']" % chart["id"])
        # Circle coordinates are local pixels. Resolve the exported SVG transform into mm.
        match = re.fullmatch(r"translate\((\S+) (\S+)\) scale\((\S+)\)", group.get("transform"))
        self.assertIsNotNone(match)
        x, y, scale = map(float, match.groups())
        marks = group.findall(".//*[@data-row]")
        self.assertCountEqual([int(m.get("data-row")) for m in marks], range(len(TABLE["rows"])))
        for mark in marks:
            radius = scale * float(mark.get("r"))
            self.assertTrue(radius <= x + scale * float(mark.get("cx")) <= width - radius)
            self.assertTrue(radius <= y + scale * float(mark.get("cy")) <= height - radius)

    def test_first_chart_fits_page_with_explicit_or_resolved_template(self):
        landscape = dict(width_mm=183, height_mm=86)
        for size, options in [
            (landscape, dict(template_id="tpl-scatter")),
            ({}, dict(chart_type="scatter")),
            (landscape, dict(template_id="tpl-scatter", journal_id="nature-double")),
            (dict(journal_id="nature-single"), dict(chart_type="scatter")),
        ]:
            with self.subTest(size=size, options=options):
                doc = server.tool_figure_create(size)["doc"]
                canvas = copy.deepcopy(doc["canvas"])
                created = self.create(doc, **options)
                self.assertEqual(created["canvas"], canvas)
                self.assert_visible(created)

    def test_explicit_rectangle_overrides_template_and_can_touch_edge(self):
        doc = server.tool_figure_create(dict(width_mm=183, height_mm=86))["doc"]
        for rect in [dict(x=12, y=8, w=98, h=65), dict(x=0, y=0, w=183, h=86)]:
            with self.subTest(rect=rect):
                created = self.create(doc, template_id="tpl-scatter", transform=rect)
                chart = next(el for el in created["elements"] if el["type"] == "chart")
                self.assertEqual({key: chart["transform"][key] for key in rect}, rect)
                self.assert_visible(created)
        with self.assertRaisesRegex(server.ToolError, "transform"):
            self.create(doc, chart_type="scatter", transform={"w": 0})
        self.assertEqual(doc["elements"], [])

    def test_existing_layout_and_composite_keep_template_geometry(self):
        doc = server.tool_figure_create(dict(width_mm=200, height_mm=200))["doc"]
        for template in ("tpl-composite-2x2", "tpl-scatter"):
            with self.subTest(template=template):
                base = copy.deepcopy(doc["elements"])
                expected = server.bcall("presets.template_from_stats", template_id=template,
                                        data=TABLE)["elements"]
                doc = server.tool_figure_create_chart(dict(
                    doc=doc, template_id=template, data={"inline": TABLE}))["doc"]
                self.assertEqual(doc["elements"][:len(base)], base)
                self.assertEqual([el["transform"] for el in doc["elements"][len(base):]],
                                 [el["transform"] for el in expected])
