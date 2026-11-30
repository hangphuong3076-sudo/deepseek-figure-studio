# -*- coding: utf-8 -*-
import json
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image
from py import svg_export


MCP_DIR = Path(__file__).resolve().parent


class ExportScopeTests(unittest.TestCase):
    def test_pdfium_export_keeps_straight_alpha_exact_pixels_and_physical_pdf_size(self):
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="10mm" height="10mm" '
            'viewBox="0 0 10 10"><rect x="1" y="1" width="8" height="8" '
            'fill="#ff0000" fill-opacity="0.5"/></svg>')
        with tempfile.TemporaryDirectory(prefix="figure-pdfium-alpha-") as temporary:
            png = Path(temporary) / "alpha.png"
            svg_export.export_svg(svg, {}, png, "png", dpi=96, transparent=True)
            with Image.open(png) as image:
                self.assertEqual(image.size, (38, 38))
                self.assertAlmostEqual(image.info["dpi"][0], 96, delta=0.05)
                red = image.convert("RGBA").getpixel((19, 19))
                self.assertEqual(red[:3], (255, 0, 0))
                self.assertIn(red[3], (127, 128))
                self.assertEqual(image.convert("RGBA").getpixel((0, 0))[3], 0)

            pdf_path = Path(temporary) / "page.pdf"
            svg_export.export_svg(svg, {}, pdf_path, "pdf", dpi=96)
            pdf = pdfium.PdfDocument(str(pdf_path))
            try:
                self.assertEqual(len(pdf), 1)
                box = pdf[0].get_mediabox()
                self.assertAlmostEqual(box[2] - box[0], 10 * 72 / 25.4, delta=0.01)
                self.assertAlmostEqual(box[3] - box[1], 10 * 72 / 25.4, delta=0.01)
            finally:
                pdf.close()

    def test_svg2pdf_media_box_mismatch_is_rejected_without_page_repair(self):
        svg2pdf_py, _, font_db = svg_export._load_pdf_engine()
        wrong_svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="20mm" height="10mm" '
            'viewBox="0 0 20 10"><rect width="20" height="10"/></svg>')
        wrong_pdf = svg2pdf_py.svg_to_pdf(
            svg_export._svg2pdf_input(wrong_svg, 20, 10), font_db)

        class Converter:
            @staticmethod
            def svg_to_pdf(_svg, _font_db):
                return wrong_pdf

        with patch.object(svg_export, "_load_pdf_engine",
                          return_value=(Converter, pdfium, font_db)):
            with self.assertRaisesRegex(ValueError, "超过 0.01pt"):
                svg_export._open_pdf(wrong_svg, 10, 10)

    def test_workbench_validator_accepts_chart_and_keeps_panel_scope(self):
        script = r"""
const assert = require('assert');
const fs = require('fs');
for (const name of ['figdoc', 'palette', 'presets', 'data', 'ops']) {
  require('./lib/' + name + '.js');
}
const presetBundle = {};
for (const name of ['journals', 'templates', 'palettes']) {
  presetBundle[name] = JSON.parse(fs.readFileSync('../presets/' + name + '.json', 'utf8'));
}
FigPresets.load(presetBundle);
const phase5 = require('./viewer_static/app/main.js');
const base = FigDoc.create({width_mm: 120, height_mm: 90, title: 'scope-test'});
const data = {columns: ['Binding energy', 'Intensity'], rows: [[1200, 50], [1100, 65], [800, 80], [300, 45]]};
const applied = FigOps.applyAll(base, [{
  op: 'apply_template', template_id: 'tpl-xps-two-regions', data,
  options: {journal_id: 'nature-single', palette_id: 'npg'}
}], {source: 'user', label: 'scope-test'});
assert.strictEqual(applied.applied, 1);
const doc = applied.doc;
const panel = doc.elements.find(el => el.type === 'panel');
const charts = doc.elements.filter(el => el.type === 'chart');
assert.strictEqual(charts.length, 2);
for (const chart of charts) {
  assert.strictEqual(phase5.assertRenderable(doc, chart.id), true);
}
assert.strictEqual(phase5.assertRenderable(doc, panel.id), true);
const duplicate = JSON.parse(JSON.stringify(doc));
duplicate.elements.find(el => el.type === 'chart').id = charts[1].id;
assert.throws(() => phase5.assertRenderable(duplicate, charts[1].id), /唯一有效/);
const invalid = JSON.parse(JSON.stringify(doc));
invalid.elements.push({
  id: 'plain-shape', type: 'rect', x: 0, y: 0,
  transform: {x: 1, y: 1, w: 5, h: 5}, style: {fill: '#fff'}
});
assert.throws(() => phase5.assertRenderable(invalid, 'plain-shape'), /panel 或 chart/);
console.log(JSON.stringify({ok: true, panel: panel.id, charts: charts.map(el => el.id)}));
"""
        proc = subprocess.run(
            ['node', '-e', script], cwd=str(MCP_DIR), capture_output=True,
            text=True, encoding='utf-8', errors='replace', timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + '\n' + proc.stderr)
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(payload['ok'])
        self.assertEqual(len(payload['charts']), 2)


if __name__ == '__main__':
    unittest.main()
