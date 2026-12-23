"""Workstation integration: local two-file preview, refresh and safe tab rollback."""

from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree as ET
import sys
import tempfile
import unittest

from test_modal_layout import HAS_PLAYWRIGHT, _launch_chromium, _ViewerServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pair_samples import sample


@unittest.skipUnless(HAS_PLAYWRIGHT, "需要 Playwright 和 Chrome/Chromium")
class PairUI(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright

        sandbox = tempfile.TemporaryDirectory(prefix="figure-pair-ui-")
        self.addCleanup(sandbox.cleanup)
        self.inputs = Path(sandbox.name) / "input"
        sample(self.inputs)
        server = _ViewerServer(sandbox.name)
        self.addCleanup(server.stop)
        server.wait_ready()
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        browser = _launch_chromium(pw)
        self.addCleanup(browser.close)
        self.page = browser.new_page(viewport={"width": 1280, "height": 760})
        self.errors = []
        self.page.on("pageerror", lambda exc: self.errors.append(str(exc)))
        self.page.set_default_timeout(9000)
        self.export_url = server.base + "/api/export"
        self.page.goto(server.base + "/")
        self.page.wait_for_selector("#task-data-pair")
        self.page.click("#task-data-pair")

    def files(self, left, right):
        self.page.set_input_files("#pair-left", self.inputs / left)
        self.page.set_input_files("#pair-right", self.inputs / right)

    def preview(self):
        page = self.page
        page.click("[data-pair-preview]")
        page.wait_for_selector(".pair-result img, .pair-error")
        self.assertFalse(page.locator(".pair-error").count(), page.inner_text(".pair-message"))
        self.assertTrue(page.get_attribute(".pair-result img", "src").startswith("blob:"))
        self.assertTrue(page.is_enabled("[data-pair-apply]"))

    def assert_updated_exports(self):
        import pypdfium2 as pdfium
        from PIL import Image, ImageChops

        doc = self.page.evaluate("App.doc")
        exported = {}
        for fmt in ("svg", "pdf", "png"):
            response = self.page.request.post(
                self.export_url, data={"doc": doc, "format": fmt, "dpi": 300}
            )
            self.assertTrue(response.ok, response.body()[:300])
            exported[fmt] = response.body()

        svg = ET.fromstring(exported["svg"])
        svg_text = " ".join("".join(t.itertext()) for t in svg.findall(".//{*}text"))
        with pdfium.PdfDocument(exported["pdf"]) as pdf:
            self.assertEqual(len(pdf), 1)
            sheet = pdf[0]
            pdf_text = sheet.get_textpage().get_text_bounded()
            for text in (svg_text, pdf_text):
                labels = " ".join(text.split())
                for new in ("WT 60 °C", "K142A 53.5 °C", "-6.50 °C"):
                    self.assertIn(new, labels)
                for old in ("WT 59 °C", "K142A 52.5 °C"):
                    self.assertNotIn(old, labels)
            # The PNG must reproduce the checked PDF, including all legend pixels.
            with Image.open(BytesIO(exported["png"])) as png:
                self.assertEqual(png.format, "PNG")
                for dpi in png.info["dpi"]:
                    self.assertAlmostEqual(dpi, 300, delta=0.1)
                bitmap = sheet.render(scale=300 / 72)
                try:
                    reference = bitmap.to_pil().convert("RGB")
                    self.assertEqual(png.size, reference.size)
                    self.assertIsNone(ImageChops.difference(png.convert("RGB"), reference).getbbox())
                finally:
                    bitmap.close()

    def test_wrong_temperature_can_be_corrected_without_restarting(self):
        page = self.page
        page.select_option("#pair-mode", "kinetics_dsf")
        bad = self.inputs / "fahrenheit.csv"
        source = (self.inputs / "dsf.csv").read_text(encoding="utf8")
        bad.write_text(source.replace("°C", "°F"), encoding="utf8")
        self.files("kinetics.csv", bad.name)
        page.select_option("#pair-reference", "WT")
        page.click("[data-pair-preview]")
        page.wait_for_selector(".pair-error")
        self.assertIn("°C", page.inner_text(".pair-message"))
        self.assertTrue(page.is_disabled("[data-pair-apply]"))
        self.assertFalse(page.locator(".pair-result img").count())
        self.assertEqual(page.evaluate("App.doc.elements.length"), 0)
        page.set_input_files("#pair-right", self.inputs / "dsf.csv")
        page.wait_for_selector("#pair-reference:enabled")
        self.assertEqual(page.input_value("#pair-reference"), "")
        page.select_option("#pair-reference", "WT")
        self.preview()
        self.assertIn("-6.50 °C", page.inner_text(".pair-metrics"))
        self.assertFalse(self.errors)

    def test_tsv_correction_keeps_the_other_table_and_reference(self):
        page = self.page
        page.select_option("#pair-mode", "kinetics_dsf")
        for stem in ("kinetics", "dsf"):
            text = (self.inputs / (stem + ".csv")).read_text(encoding="utf8")
            (self.inputs / (stem + ".TSV")).write_text(text.replace(",", "\t"), encoding="utf8")
        (self.inputs / "bad.tsv").write_text("x\ty\ty\n1\t2\t3\n", encoding="utf8")
        self.files("bad.tsv", "dsf.TSV")
        page.wait_for_selector("#pair-reference:enabled")
        page.select_option("#pair-reference", "WT")
        page.click("[data-pair-preview]")
        page.wait_for_selector(".pair-error")
        self.assertEqual(page.evaluate("document.activeElement.id"), "pair-left")
        self.assertTrue(page.is_disabled("[data-pair-apply]"))
        page.set_input_files("#pair-left", self.inputs / "kinetics.TSV")
        self.assertEqual(page.input_value("#pair-reference"), "WT")
        self.preview()
        self.assertIn("-6.50", page.inner_text(".pair-metrics"))
        self.assertEqual(page.evaluate("App.doc.elements.length"), 0)
        self.assertFalse(self.errors)

    def test_dsf_refresh_return_to_original(self):
        page = self.page
        page.select_option("#pair-mode", "kinetics_dsf")
        self.files("kinetics.csv", "dsf.csv")
        page.wait_for_selector("#pair-reference:enabled")
        self.assertEqual(page.input_value("#pair-reference"), "")
        page.select_option("#pair-reference", "WT")
        self.preview()
        self.assertIn("-6.50", page.inner_text(".pair-metrics"))
        self.assertEqual(page.evaluate("App.doc.elements.length"), 0)
        page.click("[data-pair-apply]")
        page.wait_for_selector(".pair-modal", state="detached")
        first_id = page.evaluate("App.doc.id")
        page.wait_for_function(
            """() => {
                const view = document.querySelector('#stage').getBoundingClientRect();
                const fig = document.querySelector('#svg-stage').getBoundingClientRect();
                const badge = document.querySelector('#editor-size-badge').getBoundingClientRect();
                return fig.right <= view.right && badge.top >= fig.bottom;
            }"""
        )
        self.assertEqual(page.evaluate("App.doc.meta.metrics.delta_tm"), -6.5)
        path = self.inputs / "dsf.csv"
        lines = path.read_text(encoding="utf8").splitlines()
        rows = [line.split(",") for line in lines[1:]]
        path.write_text(
            "Temperature (°C),K142A,WT\n"
            + "\n".join(f"{float(t)+1},{variant},{wt}" for t, wt, variant in rows),
            encoding="utf8",
        )
        page.click("#btn-data-pair")
        self.assertEqual(page.input_value("#pair-mode"), "refresh")
        self.assertEqual(page.input_value("#pair-reference"), "WT")
        self.assertTrue(page.is_disabled("#pair-reference"))
        self.files("kinetics.csv", "dsf.csv")
        self.preview()
        self.assertIn("60 °C", page.inner_text(".pair-metrics"))
        self.assertIn("59 °C", page.inner_text(".pair-metrics"))
        self.assertEqual(page.evaluate("App.doc.meta.metrics.tm.WT"), 59)
        page.click("[data-pair-apply]")
        page.wait_for_selector("#btn-pair-original")
        self.assertNotEqual(page.evaluate("App.doc.id"), first_id)
        self.assertEqual(page.evaluate("App.doc.meta.metrics.tm.WT"), 60)
        self.assert_updated_exports()
        page.click("#btn-pair-original")
        page.wait_for_function("id => App.doc.id === id", arg=first_id)
        self.assertEqual(page.evaluate("App.doc.meta.metrics.tm.WT"), 59)
        self.assertFalse(self.errors)

    def test_her_cancel_and_reject_stale_preview(self):
        page = self.page
        page.set_viewport_size({"width": 960, "height": 600})
        self.files("her_polarization.csv", "raman_ru_nc.txt")
        self.preview()
        self.assertIn("1352", page.inner_text(".pair-metrics"))
        self.assertTrue(page.is_visible("[data-pair-apply]"))
        page.set_input_files("#pair-left", self.inputs / "kinetics.csv")
        self.assertTrue(page.is_disabled("[data-pair-apply]"))
        self.assertFalse(page.locator(".pair-result img").count())
        page.keyboard.press("Escape")
        page.wait_for_selector(".pair-modal", state="detached")
        self.assertEqual(page.evaluate("App.doc.elements.length"), 0)
        self.assertFalse(self.errors)


if __name__ == "__main__":
    unittest.main()
