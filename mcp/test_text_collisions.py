"""Exercise collisions in the rendered SVG, without guessing label widths."""

from unittest import TestCase, mock

import server
from pair_review import inspect_svg
import svg_export


def inspect(body, *, pair=False, origin=(0, 0)):
    x, y = origin
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="60mm" height="24mm" '
           f'viewBox="{x} {y} 60 24" font-family="DejaVu Sans" font-size="4">'
           f'{body}</svg>')
    return inspect_svg(svg, {"meta": {"recipe": "her_raman"}} if pair else {})


class TextCollisions(TestCase):
    def test_panel_and_heading_or_two_headings(self):
        heading = '<text data-fig-id="heading-b" x="7" y="7">Raman spectrum</text>'
        for label in (
            '<text data-fig-id="panel-b" x="7" y="7">b</text>',
            '<text data-fig-id="heading-a" x="7" y="7">HER polarization</text>',
        ):
            with self.subTest(label=label):
                result = inspect(heading + label, pair=True)
                self.assertEqual(result["status"], "issue", result)
                self.assertIn("独立文字", result["issues"][0])
                self.assertLess(result["overlap_mm"][0], 10)
                self.assertTrue(3 < result["overlap_mm"][1] < 7)
        self.assertEqual(inspect(heading + label.replace('y="7"', 'y="17"'), pair=True)["status"], "pass")

    def test_nested_labels_with_opacity(self):
        label = '<text x="0" y="0" opacity="0.5">Intensity</text>'
        axis = '<g transform="translate(10 20) rotate(-90)">' + label + '</g>'
        other = '<text x="10" y="20" transform="rotate(-90 10 20)">Intensity</text>'
        self.assertEqual(inspect(axis + other)["status"], "issue")
        self.assertEqual(inspect(axis + axis)["status"], "issue")
        self.assertEqual(inspect(axis + '<g opacity="0">' + other + '</g>')["status"], "pass")

    def test_self_overlap_and_touching_boxes_without_ink_overlap_are_legal(self):
        # A single rich-text label has one silhouette even for overstruck spans.
        rich = '<text y="7"><tspan x="5">X</tspan><tspan x="5">X</tspan></text>'
        self.assertEqual(inspect(rich)["status"], "pass")
        # A separate label in the middle of a gap between two glyphs.
        gap = '<text y="7"><tspan x="5">X</tspan><tspan x="20">X</tspan></text>'
        self.assertEqual(inspect(gap + '<text x="10" y="7">Y</text>')["status"], "pass")

    def test_scoped_page_origin_and_edge(self):
        label = '<text data-fig-id="local" x="0" y="0">test</text>'
        nested = '<g transform="translate(100 57)">' + label + '</g>'
        self.assertEqual(inspect(nested, pair=True, origin=(92, 50))["status"], "pass")
        cropped = '<text data-fig-id="panel-b" x="151.7" y="55">b</text>'
        result = inspect(cropped, origin=(92, 50))
        self.assertIn("文字触及或超出画布", result["issues"])
        self.assertFalse(any("锚点" in s for s in result["issues"]))

    def test_constant_render_count_and_empty_figure(self):
        path = '<path d="M 0 12 L 60 12" stroke="black" data-chart-part="series"/>'
        labels = "".join(f'<text x="{i%20*2+3}" y="{i//20*4+4}" font-size="1">I</text>'
                         for i in range(80))
        with mock.patch.object(svg_export, "render_alpha", wraps=svg_export.render_alpha) as render:
            self.assertEqual(inspect(path)["status"], "pass")
            self.assertEqual(render.call_count, 0)
            self.assertEqual(inspect(path.replace("12", "21") + labels)["status"], "pass")
            self.assertEqual(render.call_count, 2)
        self.assertEqual(inspect('<text x="1" y="2"> </text>')["status"], "pass")

    def test_chart_and_label_collision(self):
        body = ('<text x="4" y="10">Pressure</text>'
                '<line x1="1" y1="9" x2="40" y2="9" stroke="black" data-chart-part="axis-frame"/>')
        result = inspect(body)
        self.assertEqual(result["status"], "issue", result)
        self.assertIn("轴框相交", result["issues"][0])

    def test_ms_value_backing_only_covers_its_own_bar(self):
        chart = ('<g data-render="ms-composition">'
                 '<rect x="1" y="2" width="52" height="16" data-chart-part="series" data-ms-value="40"/>'
                 '<rect x="3" y="4" width="15" height="9" fill="white" fill-opacity="0.9"/>'
                 '<text x="4" y="10" data-ms-value-label="true">40%</text></g>')
        self.assertEqual(inspect(chart)["status"], "pass")
        for conflict in (
            chart.replace('x="4"', 'x="24"'),
            chart.replace('fill-opacity="0.9"', 'fill-opacity="0.1"'),
            chart + '<line x1="1" y1="9" x2="40" y2="9" stroke="red" data-chart-part="axis-frame"/>',
            chart + '<text x="25" y="10">other</text>',
        ):
            self.assertIn("轴框相交", inspect(conflict)["issues"][0])

    def test_inset_hides_only_prior_ink_with_opaque_backing(self):
        line = '<path d="M1 9 H50" stroke="black" data-chart-part="series"/>'
        backing = '<rect data-fig-id="shape-insetbg-1" x="2" y="4" width="28" height="10" fill="#FFFFFF"/>'
        label = '<g data-fig-id="chart-inset-1"><text x="4" y="10">Inset</text></g>'
        self.assertEqual(inspect(line + backing + label)["status"], "pass")
        for body in (
            backing + line + label,
            line + backing.replace('<rect ', '<rect opacity="0.5" ') + label,
            line + backing + label + '<text x="32" y="10">Outer</text>',
        ):
            self.assertIn("轴框相交", inspect(body)["issues"][0])
