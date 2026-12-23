"""Fresh svg2pdf vector exports: strict replay, semantic identity and fallback."""
import base64
import hashlib
import io
import re
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pypdfium2 as pdfium
from PIL import Image
from py import svg_export


def figure(value=9):
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="40mm" height="18mm" viewBox="0 0 40 18">'
        '<text x="1" y="5" font-family="Arial, DejaVu Sans" font-size="4">T = 25 °C</text>'
        '<text x="1" y="13" font-family="Times New Roman, DejaVu Serif" font-size="4">数据 Y</text>'
        f'<circle cx="32" cy="{value}" r="1" fill-opacity=".7"/>'
        '<circle cx="36" cy="5" r="1" fill-opacity=".5"/></svg>'
    )


def inspect_page(data):
    with pdfium.PdfDocument(data) as pdf:
        page = pdf[0]
        text = page.get_textpage()
        bitmap = page.render(scale=300 / 72)
        try:
            return dict(
                pages=len(pdf), media=page.get_mediabox(), text=text.get_text_bounded(),
                boxes=[text.get_charbox(i) for i in range(text.count_chars())],
                objects=[(item.type, item.get_bounds()) for item in page.get_objects()],
                pixels=hashlib.sha256(bytes(bitmap.buffer)).digest(),
            )
        finally:
            bitmap.close()
            text.close()
            page.close()


class RasterEquivalenceTests(unittest.TestCase):
    def test_white_compositing_uses_all_pixels_and_preserves_partial_alpha(self):
        with Image.new("RGBA", (256, 256), (19, 101, 200, 255)) as rgba:
            with patch.object(Image, "alpha_composite", side_effect=AssertionError("opaque")):
                with svg_export._on_white(rgba) as rgb:
                    self.assertEqual(rgb.tobytes(), rgba.convert("RGB").tobytes())
            for edge_only in (True, False):
                if edge_only:
                    rgba.putpixel((255, 255), (0, 1, 2, 254))
                else:
                    rgba.putdata([(c, 255-c, c ^ 123, a) for a in range(256) for c in range(256)])
                with Image.new("RGBA", rgba.size, "white") as white:
                    expected = Image.alpha_composite(white, rgba).convert("RGB")
                with svg_export._on_white(rgba) as rgb:
                    self.assertEqual(rgb.tobytes(), expected.tobytes())

    def test_alpha_layer_matches_rgba_after_pdf_handles_close(self):
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="17mm" height="9mm" '
               'viewBox="0 0 17 9"><circle fill-opacity=".5" cx="7" cy="4" r="3"/></svg>')
        pdf, _ = svg_export._open_pdf(svg, 17, 9)
        with pdf, svg_export._pdf_to_rgba(pdf, 17, 9, 300) as image:
            expected = image.getchannel("A")
        with svg_export.render_alpha(svg, {}, 300) as alpha:
            self.assertEqual(alpha.mode, "L")
            self.assertEqual(alpha.size, expected.size)
            self.assertEqual(alpha.tobytes(), expected.tobytes())
            self.assertEqual(alpha.getextrema()[0], 0)
            self.assertGreater(alpha.getextrema()[1], 60)

    def test_alpha_and_rgba_crop_or_pad_at_most_one_pixel(self):
        for mode in ("L", "RGBA"):
            for size in ((4, 2), (2, 4), (2, 2), (4, 4)):
                with self.subTest(mode=mode, size=size):
                    source = Image.new(mode, (3, 3), "white")
                    expected = source.crop((0, 0, *size))
                    with svg_export._exact_canvas(source, size) as canvas:
                        self.assertEqual(canvas.tobytes(), expected.tobytes())
            with self.assertRaises(ValueError):
                svg_export._exact_canvas(Image.new(mode, (3, 3)), (5, 3))


class PdfReproTests(unittest.TestCase):
    def setUp(self):
        document, self.original = svg_export._open_pdf(figure(), 40, 18)
        document.close()

    def test_single_font_resource_order_does_not_change_replay(self):
        images = []
        for n in range(3):
            buffer = io.BytesIO()
            with Image.new("RGB", (3, 3), (n * 100, 20, 90)) as im:
                im.save(buffer, "PNG")
            inline = base64.b64encode(buffer.getvalue()).decode("ascii")
            images.append(f'<image x="{4+n*6}" y="9" width="5" height="5" '
                          f'href="data:image/png;base64,{inline}"/>')
        svg = re.sub(r'<text x="1" y="13".*?</text>', "".join(images), figure())
        document, raw = svg_export._open_pdf(svg, 40, 18)
        document.close()
        self.assertLess(raw.count(b"  /Subtype /Type0\n"), 2)
        # Force two opposite permutations rather than relying on random
        # iteration order to expose the difference on a particular run.
        asc = desc = raw
        for name in (b"gs", b"xo"):
            lines = re.findall(rb"      /" + name + rb"\d+ \d+ 0 R\n", raw)
            self.assertGreaterEqual(len(lines), 2)
            asc = asc.replace(b"".join(lines), b"".join(sorted(lines)))
            desc = desc.replace(b"".join(lines), b"".join(sorted(lines, reverse=True)))
        self.assertNotEqual(asc, desc)
        with patch.object(svg_export, "_load_pdf_engine", side_effect=AssertionError):
            self.assertEqual(svg_export._stable_font_pdf(desc), asc)
            self.assertEqual(svg_export._stable_font_pdf(asc), asc)
            # Fail closed on an unfamiliar writer, page tree or xref layout.
            for other in (desc.replace(b"(svg2pdf)", b"(unknown)"),
                          desc.replace(b"/Count 1", b"/Count 2"),
                          desc.replace(b"\nxref\n", b"\nxref ")):
                self.assertIs(svg_export._stable_font_pdf(other), other)
        self.assertEqual(inspect_page(asc), inspect_page(desc))

    def test_mixed_font_replay_preserves_text_positions_and_detects_changed_value(self):
        if self.original.count(b"  /Subtype /Type0\n") < 2:
            self.skipTest("No distinct font families in the local svg2pdf output")
        expected = inspect_page(self.original)
        self.assertIn("25", expected["text"])
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "export.pdf"
            def render(value=9, bundle=None):
                svg_export.export_svg(figure(value), {}, path, "pdf", _bundle_pdf=bundle)
                return path.read_bytes()

            first = render()
            self.assertEqual(expected, inspect_page(first))
            self.assertNotEqual(first, self.original)
            shared = {}
            # A raster-first bundle must not return the unstabilized vector bytes.
            svg_export.export_svg(figure(), {}, Path(temp) / "plot.png", "png", _bundle_pdf=shared)
            self.assertEqual(render(bundle=shared), first)
            self.assertEqual(render(), first)
            changed = render(12)
            changed_info = inspect_page(changed)
            self.assertEqual(expected["text"], changed_info["text"])
            self.assertNotEqual(first, changed)
            self.assertNotEqual(expected["pixels"], changed_info["pixels"])
            self.assertNotEqual(expected["objects"], changed_info["objects"])

    def test_unknown_layout_or_writer_failure_retains_original_bytes(self):
        for other in (self.original + b"\n", self.original.replace(b"(svg2pdf)", b"(foreign)")):
            with patch.object(svg_export, "_load_pdf_engine", side_effect=AssertionError):
                self.assertIs(svg_export._stable_font_pdf(other), other)
        with patch.object(svg_export, "_without_generated_id", return_value=None):
            self.assertIs(svg_export._stable_font_pdf(self.original), self.original)
        with patch.object(pdfium.PdfDocument, "save", side_effect=pdfium.PdfiumError("test")):
            self.assertIs(svg_export._stable_font_pdf(self.original), self.original)

    def test_unrecognized_or_encrypted_trailers_are_never_rewritten(self):
        key = b"0123456789ABCDEF" * 2
        body = b"%PDF-1.7\r\nxref\r\ntrailer\r\n<</Info 7 0 R /Root 2 0 R /Size 8"
        tail = b"/ID[<" + key + b"><" + key + b">]>>\r\nstartxref\r\n10\r\n%%EOF\r\n"
        for case in (body + b"/Encrypt 9 0 R" + tail, body + b"/Prev 123" + tail,
                     body + tail.replace(b"10\r\n", b"11\r\n"), body + tail + b"more"):
            self.assertIsNone(svg_export._without_generated_id(case))
