import json
import io
import math
import os
from pathlib import Path
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


class MsViewerExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="ms-http-export-")
        cls.old_data_dir = os.environ.get("FIGURE_DATA_DIR")
        cls.old_electron = os.environ.pop("ELECTRON_RUN_AS_NODE", None)
        os.environ["FIGURE_DATA_DIR"] = str(Path(cls.temp.name) / "data")
        import server
        from test_modal_layout import _ViewerServer
        cls.server = server
        cls.viewer = _ViewerServer(os.environ["FIGURE_DATA_DIR"],
                                   python_exe=os.environ.get("FIGURE_TEST_PYTHON", sys.executable))
        cls.viewer.wait_ready()

    @classmethod
    def tearDownClass(cls):
        cls.viewer.stop()
        if cls.server._BRIDGE is not None:
            bridge_process = cls.server._BRIDGE._proc
            cls.server._BRIDGE._kill()
            if bridge_process is not None:
                bridge_process.wait(timeout=5)
        if cls.old_data_dir is None:
            os.environ.pop("FIGURE_DATA_DIR", None)
        else:
            os.environ["FIGURE_DATA_DIR"] = cls.old_data_dir
        if cls.old_electron is not None:
            os.environ["ELECTRON_RUN_AS_NODE"] = cls.old_electron
        cls.temp.cleanup()

    def export_bytes(self, doc, fmt, **options):
        request = urllib.request.Request(
            self.viewer.base + "/api/export",
            data=json.dumps({"doc": doc, "format": fmt, "dpi": 300, **options}, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            self.fail("viewer export HTTP %d: %s" % (exc.code, exc.read().decode("utf-8", "replace")))

    def export_svg(self, doc):
        return self.export_bytes(doc, "svg").decode("utf-8")

    def test_scoped_ms_composition_legend_is_visible_in_cold_and_warm_png(self):
        import copy
        from PIL import Image
        _, doc = self.publication_docs()[-1]
        first = next(e for e in doc["elements"] if e["type"] == "chart")
        second = copy.deepcopy(first)
        second["id"] = "second-composition"
        second["transform"]["x"] = 140
        doc["elements"].append(second)
        for chart in (second, first, second):
            svg = self.export_bytes(doc, "svg", panel_id=chart["id"]).decode("utf-8")
            root = ET.fromstring(svg)
            selected = root.find(".//*[@data-fig-id='%s']" % chart["id"])
            self.assertIsNotNone(selected)
            legends = selected.findall(".//*[@data-ms-legend='true']")
            self.assertEqual(len(legends), 2)
            self.assertEqual({t.text for t in legends}, {"Pyrazines", "Acids"})
            png = self.export_bytes(doc, "png", panel_id=chart["id"])
            self.assertEqual(png, self.export_bytes(doc, "png", panel_id=chart["id"]))
            image = Image.open(io.BytesIO(png)).convert("RGB")
            # MS text boxes are in 300-dpi chart coordinates, the exact scoped PNG origin.
            for text in legends:
                x,y,w,h = map(float, text.get("data-ms-text-box").split(","))
                self.assertLess(min(image.crop((int(x),int(y),math.ceil(x+w),math.ceil(y+h))).getextrema()[0]), 100)

    def publication_docs(self):
        base = self.server.tool_figure_create({"width_mm": 89, "height_mm": 130})["doc"]
        cases = [
            ("tpl-ms-stick", {"query_peaks": [[39, 30], [40, 31], [94, 100], [399, .01]]},
             {"nominal_mass": True, "mirror_query_peaks": [[39, 30], [40, 31], [94, 100]], "library_name": "User EI library", "library_score": 81}),
            ("tpl-gcms-tic-overlay", {"traces": [{"run_label": "Oil 300", "chart": {
                "columns": ["rt_min", "raw"], "rows": [[22.7, 1], [22.8, 10], [22.9, 2], [23, 8], [23.1, 1]]}}]},
             {"x_range": [22.7, 23.1], "numbered_labels": True,
              "peak_labels": [{"x": 22.8, "label": "Fatty acid candidate A"}, {"x": 23, "label": "Fatty acid candidate B"}], "normalization_note": True}),
            ("tpl-gcms-class-composition", {"chart_rows": [[300, "吡嗪类", 60], [300, "酸类", 40]],
                "figure_notes": ["Percent basis: all integrated peak area.", "Kept share: 85%."],
                "report_rule": {"rule_label": "User reporting rule: top 50"}},
             {"language": "en", "label_map": {"吡嗪类": "Pyrazines", "酸类": "Acids"}, "horizontal": True, "value_label_min_pct": 10}),
        ]
        return [(template, self.server.tool_figure_ms_figure({"doc": base, "template_id": template, "result": result,
                "parameters": params})["doc"]) for template, result, params in cases]

    def test_journal_png_pdf_svg_via_http(self):
        from PIL import Image
        import pypdfium2
        for template, doc in self.publication_docs():
            with self.subTest(template=template):
                svg = self.export_svg(doc)
                self.assertIn('data-render="ms-', svg)
                image = Image.open(io.BytesIO(self.export_bytes(doc, "png")))
                self.assertEqual(image.size, (math.ceil(89 * 300 / 25.4), math.ceil(130 * 300 / 25.4)))
                self.assertAlmostEqual(image.info["dpi"][0], 300, delta=.02)
                pdf = pypdfium2.PdfDocument(self.export_bytes(doc, "pdf"))
                try:
                    self.assertEqual(len(pdf), 1)
                    self.assertAlmostEqual(pdf[0].get_size()[0] * 25.4 / 72, 89, delta=.01)
                    pdf_text = pdf[0].get_textpage().get_text_range()
                    if "composition" in template:
                        self.assertIn("Kept share: 85%", pdf_text)
                        self.assertIn("User reporting rule: top 50", pdf_text)
                    if "stick" in template:
                        self.assertIn("User EI library", pdf_text)
                finally:
                    pdf.close()

    def test_browser_text_bounds_no_overlap_at_print_size(self):
        from test_modal_layout import HAS_PLAYWRIGHT, _launch_chromium
        if not HAS_PLAYWRIGHT:
            self.skipTest("Run with anaconda for actual Chromium text bounds")
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = _launch_chromium(pw)
            page = browser.new_page()
            for template, doc in self.publication_docs():
                with self.subTest(template=template):
                    page.set_content(self.export_svg(doc))
                    measured = page.evaluate(r"""() => {
                      const svg=document.querySelector('svg'), bounds=svg.getBoundingClientRect();
                      const boxes=[...svg.querySelectorAll('text')].filter(t=>t.textContent.trim()).map(t=>{
                        const r=t.getBoundingClientRect();return {label:t.textContent,x:r.x,y:r.y,right:r.right,bottom:r.bottom};});
                      return {outside:boxes.filter(r=>r.x<bounds.x-.2||r.y<bounds.y-.2||r.right>bounds.right+.2||r.bottom>bounds.bottom+.2),
                        overlaps:boxes.flatMap((a,i)=>boxes.slice(i+1).filter(b=>a.x<b.right-.1&&b.x<a.right-.1&&a.y<b.bottom-.1&&b.y<a.bottom-.1).map(b=>[a.label,b.label]))};
                    }""")
                    self.assertEqual(measured["outside"], [])
                    self.assertEqual(measured["overlaps"], [])
            browser.close()

    def test_http_export_draws_ms_sticks_from_zero_and_tic_overlay(self):
        server = self.server
        base = server.tool_figure_create({"width_mm": 120, "height_mm": 90})["doc"]
        stick_doc = server.tool_figure_ms_figure({
            "doc": base, "template_id": "tpl-ms-stick",
            "result": {"query_peaks": [[43, 30], [57, 100]]},
        })["doc"]
        stick_svg = self.export_svg(stick_doc)
        stick_root = ET.fromstring(stick_svg)
        ns = {"svg": "http://www.w3.org/2000/svg"}
        publication = stick_root.find(".//*[@data-render='ms-publication']")
        self.assertIsNotNone(publication)
        zero_y = publication.get("data-ms-zero-y")
        sticks = publication.findall(".//*[@data-ms-stick='true']")
        self.assertEqual(len(sticks), 2)
        self.assertTrue(all(line.get("y1") == zero_y and line.get("y2") != zero_y for line in sticks))
        self.assertFalse(stick_root.findall(".//svg:polyline", ns))

        tic_doc = server.tool_figure_ms_figure({
            "doc": base, "template_id": "tpl-gcms-tic-overlay",
            "result": {"traces": [{"run_label": "Run A", "chart": {
                "columns": ["rt_min", "raw"], "rows": [[0, 1], [1, 3], [2, 2]],
            }}]},
        })["doc"]
        tic_svg = self.export_svg(tic_doc)
        self.assertIn('data-render="ms-publication"', tic_svg)
        self.assertIn("data-ms-offset=", tic_svg)


if __name__ == "__main__":
    unittest.main()
