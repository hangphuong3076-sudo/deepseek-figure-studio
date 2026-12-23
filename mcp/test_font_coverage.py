"""Ensure a repeatable PDF with missing labels cannot pass scientific review."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import pypdfium2
import svg2pdf_py

import server
import svg_export
from figure_input import FigureInputError


class FontCoverageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        # No global font changes. Only the converter in this process sees
        # the isolated catalog, independent of what the host has installed.
        self.fonts = svg2pdf_py.FontDatabase()
        engine = patch.object(svg_export, "_PDF_ENGINE", (svg2pdf_py, pypdfium2, self.fonts))
        engine.start()
        self.addCleanup(engine.stop)

    def test_notdef_is_distinct_from_a_codespace_or_a_nonzero_fallback(self):
        # The writer maps CID 0 to a real Unicode string on glyph failure.
        # Even a one-character label can therefore extract as the right text.
        prefix = b"/ToUnicode 2 0 R\n1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
        block = b"1 beginbfchar\n<0001> <7532>\nendbfchar\n"
        svg_export._check_font_coverage(prefix + block, "")
        for value, expected in ((b"7532", "U+7532"), (b"D83EDDEA", "U+1F9EA")):
            missing = block.replace(b"0001", b"0000").replace(b"7532", value)
            with self.subTest(value=value), self.assertRaises(FigureInputError) as raised:
                svg_export._check_font_coverage(prefix + block + prefix + missing, "")
            self.assertIn(expected, str(raised.exception))
            self.assertEqual(raised.exception.response["error_code"], "FONT_GLYPH_MISSING")

    def test_invisible_or_blank_text_is_not_a_missing_label(self):
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="20mm" height="10mm">'
               '<defs><text>unused</text></defs><text> \n　</text>'
               '<g display="none"><text>hidden</text></g>'
               '<text opacity="0">hidden</text><rect width="10" height="10"/></svg>')
        svg_export.export_svg(svg, {}, self.root/"ok.pdf", "pdf")
        self.assertTrue((self.root/"ok.pdf").is_file())

    def test_real_converter_refuses_single_missing_glyph_even_when_others_render(self):
        from PIL import ImageFont
        try:
            path = ImageFont.truetype("DejaVuSans.ttf", 12).path
        except OSError:
            self.skipTest("The optional isolated DejaVu Sans test font is unavailable")
        self.fonts.load_font_file(path)
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="90mm" height="20mm">'
               '<text font-family="DejaVu Sans" x="5" y="20">ΔTm = -6.5 °C</text></svg>')
        target = self.root/"single.pdf"
        svg_export.export_svg(svg, {}, target, "pdf")
        original = target.read_bytes()
        with self.assertRaisesRegex(FigureInputError, r"U\+7532"):
            svg_export.export_svg(svg.replace("ΔTm", "甲 ΔTm"), {}, target, "pdf")
        self.assertEqual(target.read_bytes(), original)

    def test_no_renderable_font_preserves_existing_output_and_cache(self):
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="20mm" height="10mm">'
               '<text x="1" y="8"><tspan>ΔTm</tspan></text></svg>')
        cache = {}
        for fmt in ("pdf", "png", "jpeg", "tiff"):
            target = self.root / ("out." + fmt)
            target.write_bytes(b"previous")
            with self.subTest(fmt=fmt), self.assertRaises(FigureInputError) as raised:
                svg_export.export_svg(svg, {}, target, fmt, _bundle_pdf=cache)
            self.assertEqual(raised.exception.response["next_action"], "review_font_coverage")
            self.assertEqual(target.read_bytes(), b"previous")
            self.assertFalse(cache)

    def test_pair_failure_keeps_bundle_partial_and_avoids_blind_retry(self):
        with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts"), *sys.path]):
            from pair_samples import sample
        sample(self.root)
        out = self.root / "result"
        args = dict(recipe="kinetics_dsf", left_path=str(self.root/"kinetics.csv"),
                    right_path=str(self.root/"dsf.csv"), output_directory=str(out),
                    reference_group="WT", y_label="Initial rate (mM/s)")
        result = server.tool_figure_data_pair(args)
        self.assertEqual(result.get("status"), "needs_input")
        self.assertEqual(result["error_code"], "FONT_GLYPH_MISSING")
        self.assertFalse(result["retry_unchanged"])
        self.assertIn("空输出目录", result["error"])
        for filename in ("result.json", "manifest.json"):
            manifest = json.loads((out/filename).read_bytes())
            self.assertEqual(manifest["status"], "partial")
            self.assertEqual({e["format"] for e in manifest["errors"]}, {"svg", "pdf", "png"})
            self.assertFalse((out/"figure.svg").exists())
            self.assertTrue(all(e["error_code"] == "FONT_GLYPH_MISSING" for e in manifest["errors"]))
        self.assertFalse((out/"figure.pdf").exists() or (out/"figure.png").exists())
        self.assertFalse((out/"pair.json").exists())

        doc = server.tool_figure_load_project(dict(path=str(out/"figure.figureproj.json")))["doc"]
        single = server._run_tool("figure_export", dict(doc=doc, format="png",
                                                       out_path=str(self.root/"single.png")))
        self.assertEqual(single["error_code"], "FONT_GLYPH_MISSING")
        self.assertEqual(single["status"], "needs_input")
        self.assertFalse((self.root/"single.png").exists())
        check = server.tool_figure_check({"doc": doc})
        self.assertFalse(check["ok"])
        self.assertEqual(check["error_code"], "FONT_GLYPH_MISSING")
        self.assertEqual(check["next_action"], "review_font_coverage")
        self.assertFalse(check["retry_unchanged"])

    def test_mixed_label_keeps_minus_sign_and_chemical_indices_in_primary_font(self):
        import pair_fonts
        import xml.etree.ElementTree as ET
        root = ET.fromstring('<svg xmlns="http://www.w3.org/2000/svg">'
                             '<text font-family="A"><tspan x="3">Δ 组乙 − 组甲 CO₂ 10⁻³</tspan></text>'
                             '<text y="4">WT</text></svg>')
        original = "".join(root.itertext())
        self.assertEqual(pair_fonts._explicit_fonts(root, dict.fromkeys("组甲乙", "B")), 2)
        self.assertEqual("".join(root.itertext()), original)
        self.assertEqual([x.text for x in root[0][0]], ["组乙", "组甲"])
        self.assertEqual(root[0][0][1].tail, " CO₂ 10⁻³")
        self.assertEqual(root[0][0][0].get("font-family"), "B")
        self.assertEqual(root[0].get("font-family"), "A")
        self.assertEqual(len(root[1]), 0)

    def test_reader_trigger_does_not_require_a_common_han_prefix(self):
        from pair_fonts import needs_reader_copy
        for label in ("１", "Ａ", "𠀀", "ア", "ｱ", "㈠", "兀"):
            with self.subTest(label=label):
                self.assertTrue(needs_reader_copy(f"<text>{label} RFU</text>"))
        for label in ("WT1", "ΔTm = −6.50 °C", "CO₂ × 10⁻³", "μM·s⁻¹", "　"):
            with self.subTest(label=label):
                self.assertFalse(needs_reader_copy(f"<text>{label}</text>"))

    def test_rare_forms_need_review_even_after_local_pixels_match(self):
        import pair_fonts
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="60mm" height="20mm" '
               'viewBox="0 0 60 20"><text x="4" y="10">{label}</text></svg>')
        for label, review in (("𠀀", True), ("兀", True), ("㈠", True), ("组１", False)):
            snapshot = ("matched", 100, 50, b"same")
            with self.subTest(label=label), patch.object(pypdfium2, "PdfDocument") as pdf, \
                    patch.object(pair_fonts, "_open_pdf", return_value=(pdf.return_value, b"")), \
                    patch.object(pair_fonts, "_snapshot", side_effect=[
                        (snapshot, dict.fromkeys(label, "Local Font")), (snapshot, None)]):
                _, info = pair_fonts.compatible_copy(svg.format(label=label), b"")
                self.assertEqual(info.get("requires_font_review", False), review)

    def test_reader_uses_each_embedded_face_for_mixed_sample_ids(self):
        import pair_fonts
        import xml.etree.ElementTree as ET
        from unittest.mock import Mock
        page = Mock()

        def embedded(chars, family):
            obj = Mock()
            obj.extract.return_value = chars
            obj.get_font.return_value.is_embedded = True
            obj.get_font.return_value.get_family_name.return_value = family
            return obj

        page.get_objects.return_value = [
            embedded("组１Ａ", "Face A"), embedded("𠀀", "Face B"),
            embedded("Δ − CO₂", "Primary"),
        ]
        faces = pair_fonts._used_fonts(page, Mock())
        self.assertEqual(faces, {"组": "Face A", "１": "Face A", "Ａ": "Face A", "𠀀": "Face B"})
        root = ET.fromstring('<svg xmlns="http://www.w3.org/2000/svg">'
                             '<text>组１Ａ𠀀 − CO₂</text></svg>')
        self.assertEqual(pair_fonts._explicit_fonts(root, faces), 2)
        self.assertEqual([(e.text, e.get("font-family")) for e in root[0]],
                         [("组１Ａ", "Face A"), ("𠀀", "Face B")])
        self.assertEqual(root[0][1].tail, " − CO₂")
        page.get_objects.return_value.append(embedded("１", "Face B"))
        with self.assertRaisesRegex(ValueError, "ambiguous font"):
            pair_fonts._used_fonts(page, Mock())

    def test_reader_refuses_to_split_a_variation_sequence_or_guess_missing_face(self):
        import pair_fonts
        import xml.etree.ElementTree as ET
        for label, reason in (("组１", "unresolved glyph"), ("组\U000e0100", "complex label"),
                              ("组\u0301", "complex label")):
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, reason):
                root = ET.fromstring('<svg xmlns="http://www.w3.org/2000/svg">'
                                     f'<text>{label}</text></svg>')
                pair_fonts._explicit_fonts(root, {"组": "Face A"})

    def test_unresolved_fonts_or_ambiguous_anchors_do_not_produce_a_copy(self):
        import pair_fonts
        import xml.etree.ElementTree as ET
        root = ET.fromstring('<svg xmlns="http://www.w3.org/2000/svg">'
                             '<text text-anchor="end">组甲</text></svg>')
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            pair_fonts._align_labels(root, None, "组甲 组甲")
        with self.assertRaisesRegex(ValueError, "unresolved"):
            pair_fonts._explicit_fonts(root, {})

    def test_right_aligned_label_reuses_pdf_origin_for_the_entire_run(self):
        import pair_fonts
        import xml.etree.ElementTree as ET
        from unittest.mock import Mock
        root = ET.fromstring('<svg xmlns="http://www.w3.org/2000/svg">'
                             '<text x="167" text-anchor="end"><tspan x="167">Δ 组乙 − 组甲</tspan>'
                             '</text></svg>')
        page = Mock()
        page.get_text_range.return_value = "Δ"
        page.get_charbox.return_value = (360, 20, 366, 33)
        pair_fonts._align_labels(root, page, "AB Δ 组乙 − 组甲")
        page.get_charbox.assert_called_once_with(3, loose=True)
        self.assertEqual(root[0].get("text-anchor"), "start")
        self.assertEqual(float(root[0].get("x")), 127)
        self.assertEqual(root[0][0].get("x"), root[0].get("x"))

    def test_real_local_copy_checks_text_and_pixels_before_delivery(self):
        from pair_fonts import compatible_copy
        import xml.etree.ElementTree as ET
        from hashlib import sha256
        font = Path("C:/Windows/Fonts/Deng.ttf")
        if not font.is_file():
            self.skipTest("Optional CJK test font not installed")
        self.fonts.load_font_file(str(font))
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="60mm" height="20mm" '
               'viewBox="0 0 60 20"><text font-family="DengXian" font-size="4" '
               'x="4" y="10">组甲 vs 组乙</text></svg>')
        pdf, data = svg_export._open_pdf(svg, 60, 20)
        pdf.close()
        original = ET.fromstring(svg)
        copy, info = compatible_copy(svg, data)
        self.assertEqual("".join(ET.fromstring(copy).itertext()), "".join(original.itertext()))
        self.assertEqual(info["runs"], 2)
        self.assertEqual(info["sha256"], sha256(copy).hexdigest())
        with self.assertRaisesRegex(ValueError, "changed label"):
            compatible_copy(svg.replace('y="10"', 'y="12"'), data)

    def test_outlines_preserve_rotated_labels_when_reader_has_no_fonts(self):
        import pair_fonts
        import xml.etree.ElementTree as ET
        from PIL import ImageFont
        try:
            font = ImageFont.truetype("DejaVuSans.ttf", 12).path
        except OSError:
            self.skipTest("The optional isolated DejaVu Sans test font is unavailable")
        self.fonts.load_font_file(font)
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="60mm" height="30mm" '
               'viewBox="0 0 60 30"><g font-family="DejaVu Sans" transform="translate(1 1)">'
               '<rect width="5" height="1" fill="blue"/>'
               '<text x="12" y="25" font-size="3" transform="rotate(-90 12 25)">CO₂ − 1</text>'
               '<text x="55" y="10" text-anchor="end" font-size="4"><tspan x="55">ΔTm &amp; RFU</tspan>'
               '</text></g></svg>')
        data, detail = pair_fonts.outlined_copy(svg)
        self.assertEqual(detail["labels"], 2)
        self.assertEqual(pair_fonts.outlined_copy(svg)[0], data)
        root = ET.fromstring(data)
        self.assertEqual(list(root.iter(pair_fonts._TEXT)), [])
        self.assertEqual([n.get("aria-label") for n in root.iter() if "aria-label" in n.attrib],
                         ["CO₂ − 1", "ΔTm & RFU"])
        self.assertEqual(root[0][0].attrib, ET.fromstring(svg)[0][0].attrib)
        self.assertEqual(root[0][1].get("transform"), "rotate(-90 12 25)")
        empty = svg2pdf_py.FontDatabase()
        self.assertEqual(svg2pdf_py.svg_to_pdf(data.decode(), self.fonts),
                         svg2pdf_py.svg_to_pdf(data.decode(), empty))
        with patch.object(pair_fonts, "_glyph_path", return_value=("M1 1L3 4Z", 3)), \
                self.assertRaisesRegex(ValueError, "changed outlined"):
            # Use an unseen layer so this exercises both conversion paths.
            pair_fonts.outlined_copy(svg.replace("ΔTm", "ΔT"))

    def _outline_sample(self):
        from PIL import ImageFont
        try:
            self.fonts.load_font_file(ImageFont.truetype("DejaVuSans.ttf", 12).path)
        except OSError:
            self.skipTest("The optional isolated DejaVu Sans test font is unavailable")
        return ('<svg xmlns="http://www.w3.org/2000/svg" width="60mm" height="30mm" '
                'viewBox="0 0 60 30"><rect x="3" y="2" width="1" height="1"/>'
                '<g transform="translate(1 2)" font-family="DejaVu Sans">'
                '<text x="5" y="10" font-size="4">Intensity (a.u.)</text></g></svg>')

    def test_only_exact_text_layers_in_the_same_catalog_reuse_verified_geometry(self):
        import pair_fonts
        svg = self._outline_sample()
        with patch.object(pair_fonts, "_trace_layer", wraps=pair_fonts._trace_layer) as trace:
            first, _ = pair_fonts.outlined_copy(svg)
            calls = trace.call_count
            self.assertGreater(calls, 0)
            changed, _ = pair_fonts.outlined_copy(svg.replace('x="3"', 'x="7"'))
            self.assertEqual(changed, first.replace(b'x="3"', b'x="7"'))
            self.assertNotEqual(first, changed)
            self.assertEqual(trace.call_count, calls)
            for alternate in (svg.replace('1 2)', '1 3)'), svg.replace('Intensity', 'Signal'),
                              svg.replace('size="4"', 'size="3"'), svg.replace('x="5"', 'x="6"')):
                data, _ = pair_fonts.outlined_copy(alternate)
                self.assertNotEqual(data, first)
                self.assertGreater(trace.call_count, calls)
                calls = trace.call_count
            self.assertEqual(len(pair_fonts._OUTLINES), 4)
            self.assertEqual(pair_fonts.outlined_copy(svg)[0], first)
            self.assertGreater(trace.call_count, calls)
            calls = trace.call_count
            empty = svg2pdf_py.FontDatabase()
            with patch.object(svg_export, "_PDF_ENGINE", (svg2pdf_py, pypdfium2, empty)), \
                    self.assertRaises(ValueError):
                pair_fonts.outlined_copy(svg)
            self.assertGreater(trace.call_count, calls)
            self.assertFalse(pair_fonts._OUTLINES)

    def test_batched_glyphs_match_native_points_and_keep_reader_safe_transforms(self):
        import pair_fonts
        import xml.etree.ElementTree as ET
        svg = self._outline_sample().replace('<text ', '<text fill="#123456" ')
        with patch.object(pair_fonts, "_native_points", side_effect=AssertionError):
            fast = pair_fonts.outlined_copy(svg)
        group = ET.fromstring(fast[0])[1][0]
        self.assertTrue(group.tag.endswith("}g"))
        self.assertEqual(group.get("transform"), "scale(0.00390625)")
        self.assertEqual(group[0].get("transform"), group.get("transform"))
        self.assertEqual(group[0].get("fill"), "#123456")
        self.assertEqual(group[0].get("aria-label"), "Intensity (a.u.)")
        pair_fonts._OUTLINES.clear()
        with patch.object(pair_fonts, "_fresh_path_blocks", return_value=None), \
                patch.object(pair_fonts, "_native_points", wraps=pair_fonts._native_points) as native:
            self.assertEqual(pair_fonts.outlined_copy(svg), fast)
            self.assertTrue(native.called)

    def test_unknown_writer_and_unexpected_path_syntax_disable_batching(self):
        import pair_fonts
        self.assertIsNone(pair_fonts._fresh_path_blocks(b"%PDF-1.7\n/Filter /FlateDecode", 1))
        for block in (b"1 2 m\n3 4 v\nh", b"1 2 m\n3 4 c\nh", b"nan 2 m\n3 4 l\nh",
                      b"1 2 m\n3 4 l\n5 6 l\nh"):
            self.assertIsNone(pair_fonts._batch_points(block, pypdfium2.raw, 2))

    def test_compact_outlines_fall_back_to_verified_absolute_paths(self):
        import pair_fonts
        svg = self._outline_sample()
        compact, _ = pair_fonts.outlined_copy(svg)
        self.assertIn(b'scale(', compact)
        original = pair_fonts._glyph_path

        def damaged(obj, raw, remaining, grid, block=None):
            if grid != 1:
                return "M1 1L3 4Z", 3
            return original(obj, raw, remaining, grid, block)

        with patch.object(pair_fonts, "_glyph_path", side_effect=damaged) as convert:
            absolute, _ = pair_fonts.outlined_copy(svg.replace(
                'font-family=', 'fill="black" font-family='))
        self.assertEqual(convert.call_count, 2)
        self.assertNotIn(b'scale(', absolute)
        self.assertLess(len(compact), len(absolute))
        self.assertNotIn(b'd="M1 1L3 4Z"', absolute)

    def test_copy_mismatch_is_optional_but_changed_primary_is_fatal(self):
        from hashlib import sha256
        from pair_data import _reader_copy
        svg = "<svg>组甲</svg>"
        pdf = self.root/"figure.pdf"
        pdf.write_bytes(b"generated")
        expected = dict(svg=sha256(svg.encode()).hexdigest(), pdf=sha256(pdf.read_bytes()).hexdigest())
        report = dict(replay=dict(outputs=expected.copy()), warnings=[])
        with patch("pair_fonts.compatible_copy", side_effect=ValueError("changed ink")) as copy:
            self.assertIsNone(_reader_copy(server, svg, self.root, report))
            self.assertEqual(report["svg_compatibility"]["status"], "needs_review")
            self.assertEqual(report["replay"]["outputs"], expected)
            self.assertFalse((self.root/"figure.compat.svg").exists())
            pdf.write_bytes(b"replaced")
            with self.assertRaisesRegex(ValueError, "原图已更改"):
                _reader_copy(server, svg, self.root, report)
            copy.assert_called_once()
