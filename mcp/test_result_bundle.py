# -*- coding: utf-8 -*-
"""Real synthetic result-bundle I/O and decoder boundaries; no official case/score."""
import hashlib
import json
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path


MCP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(MCP_DIR))
import server  # noqa: E402


class ResultBundleTests(unittest.TestCase):
    def test_bundle_rejects_nonempty_and_overlapping_source_before_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            doc = self.diagram()
            source = root / "figure.figureproj.json"
            args = dict(doc=doc, output_directory=tmp, input_source=str(source),
                        output_contract={"formats": ["svg"]})
            with self.assertRaisesRegex(server.ToolError, "重叠"):
                server.tool_figure_export_bundle(args)
            self.assertFalse(list(root.iterdir()))
            server._save_project_file(doc, str(source), {})
            before = source.read_bytes()
            doc["title"] = "Edited in memory"
            with self.assertRaisesRegex(server.ToolError, "空目录"):
                server.tool_figure_export_bundle(args)
            self.assertEqual([source], list(root.iterdir()))
            self.assertEqual(source.read_bytes(), before)
            out = root / "delivery"
            args.update(output_directory=str(out))
            server.tool_figure_export_bundle(args)
            with self.assertRaisesRegex(server.ToolError, "空目录"):
                server.tool_figure_export_bundle(args)

    def test_bundle_distinct_names_and_final_digests_across_dpi(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "notes.txt"
            src.write_bytes(b"synthetic")
            result = server.tool_figure_export_bundle(dict(
                doc=self.diagram(), output_directory=str(root / "out"), input_source=str(src),
                output_contract={"formats": [
                    {"format": "png", "filename": "curve.png", "dpi": 96},
                    {"format": "png", "filename": "CURVE.PNG", "dpi": 192},
                ]}))
            self.assertEqual(result["status"], "ready_for_review", result["errors"])
            files = [v for v in result["artifacts"] if v["role"] == "export"]
            self.assertEqual([v["name"] for v in files], ["curve.png", "CURVE-2.PNG"])
            self.assertNotEqual(files[0]["decoded"]["px"], files[1]["decoded"]["px"])
            for v in files:
                self.assertEqual(hashlib.sha256(Path(v["path"]).read_bytes()).hexdigest(), v["sha256"])

    def test_wrong_dimensions_at_correct_dpi_do_not_pass_verification(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            png = root / "bad.png"
            with Image.new("RGB", (1, 1)) as im:
                im.save(png, dpi=(96, 96))
            with self.assertRaisesRegex(server.ToolError, "454, 341"):
                server._verify_bundle_artifact(png, "png", 96, (120, 90))
            svg = root / "bad.svg"
            svg.write_text('<svg width="120mm" height="90mm" viewBox="0 0 1 1"/>', encoding="utf8")
            with self.assertRaisesRegex(server.ToolError, "viewBox"):
                server._verify_bundle_artifact(svg, "svg", None, (120, 90))

    def test_failed_svg_flush_keeps_previous_file_and_removes_temporary(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "previous.svg"
            dest.write_bytes(b"old synthetic export")
            doc = self.diagram()
            with patch("os.fsync", side_effect=OSError("synthetic disk full")):
                with self.assertRaisesRegex(OSError, "disk full"):
                    server.tool_figure_export(dict(doc=doc, format="svg", out_path=str(dest)))
            self.assertEqual(dest.read_bytes(), b"old synthetic export")
            self.assertEqual(list(dest.parent.iterdir()), [dest])

    def test_final_review_catches_source_or_output_changed_after_decoding(self):
        original = server._write_bundle_json
        for target in ("source.csv", "figure.svg"):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                src, out = root / "source.csv", root / "out"
                src.write_bytes(b"sample,1")
                def change_after_decode(path, data):
                    original(path, data)
                    if path.name == "result.json" and data["status"] == "partial" and any(
                            item["role"] == "export" for item in data["artifacts"]):
                        (src if target == src.name else out / target).write_bytes(b"changed")
                with patch.object(server, "_write_bundle_json", side_effect=change_after_decode):
                    result = server.tool_figure_export_bundle(dict(
                        doc=self.diagram(), input_source=str(src), output_directory=str(out),
                        output_contract={"formats": ["svg"]}))
                self.assertEqual(result["status"], "partial")
                self.assertIn("已变化", result["errors"][-1]["fatal"])
                for name in ("result.json", "manifest.json"):
                    self.assertEqual(json.loads((out / name).read_bytes())["status"], "partial")

    def test_delivery_names_are_verified_outputs_only(self):
        ghost = "work/make_figure.py"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "out"
            source = root / "input.csv"
            source.write_bytes(b"sample,1")
            declared = dict(script_path=ghost, result_path=ghost, manifest_path=ghost, recipe_hint=ghost,
                            outputs=[dict(path=ghost)], delivery_files=[ghost], ok=False,
                            requested=dict(scriptPath=ghost, secret="redact-me"))
            result = server.tool_figure_export_bundle(dict(
                doc=self.diagram(), input_source=str(source), output_directory=str(out),
                output_contract=dict(declared, formats=[dict(format="svg", filename="chosen.svg")],
                                     custom_nested=dict(kept=17))))
            self.assertTrue(result["ok"])
            self.assertEqual(result["status"], "ready_for_review")
            self.assertCountEqual(result["delivery_files"], [p.name for p in out.iterdir()])
            self.assertIn("chosen.svg", result["delivery_files"])
            self.assertEqual(result["custom_nested"], {"kept": 17})
            self.assertEqual(result["output_contract"]["script_path"], ghost)
            self.assertEqual(result["output_contract"]["requested"]["secret"], "[REDACTED]")
            self.assertNotIn(ghost, str({k: v for k, v in result.items() if k != "output_contract"}))
            self.assertNotIn(ghost, (out / "manifest.json").read_text(encoding="utf8"))
            self.assertNotIn(b"redact-me", (out / "result.json").read_bytes())
            self.assertFalse((root / "work").exists())

    def test_late_removal_or_replacement_never_returns_a_delivery_list(self):
        original = server._write_bundle_json
        for stage, target in (("manifest.json", "figure.svg"), ("manifest.json", "manifest.json"),
                              ("result.json", "result.json"), ("result.json", "figure.svg")):
            with self.subTest(stage=stage, target=target), tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "out"
                source = Path(tmp) / "input.csv"
                source.write_bytes(b"sample,1")

                def tamper(path, data):
                    original(path, data)
                    if path.name == stage and data["status"] == "ready_for_review":
                        if target == "figure.svg":
                            (out / target).write_bytes(b"replaced")
                        else:
                            (out / target).unlink()

                with patch.object(server, "_write_bundle_json", side_effect=tamper):
                    result = server.tool_figure_export_bundle(dict(
                        doc=self.diagram(), input_source=str(source), output_directory=str(out),
                        output_contract={"formats": ["svg"]}))
                self.assertEqual(result["status"], "partial")
                self.assertNotIn("delivery_files", result)
                self.assertIn(target, result["errors"][-1]["fatal"])
                for name in ("result.json", "manifest.json"):
                    record = json.loads((out / name).read_bytes())
                    self.assertEqual(record["status"], "partial")
                    self.assertNotIn(target, [entry["name"] for entry in record["artifacts"]])

    def test_persistent_loss_of_recovery_marker_cannot_return_a_path(self):
        original = server._write_bundle_json
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "input.csv"
            source.write_bytes(b"sample,1")

            def remove_every_marker(path, data):
                original(path, data)
                if path.name == "result.json":
                    path.unlink()

            with patch.object(server, "_write_bundle_json", side_effect=remove_every_marker):
                with self.assertRaisesRegex(server.ToolError, "result.json"):
                    server.tool_figure_export_bundle(dict(
                        doc=self.diagram(), input_source=str(source), output_directory=str(root / "out"),
                        output_contract={"formats": ["svg"]}))

    def test_wrong_render_cannot_set_its_own_target_dimensions(self):
        with tempfile.TemporaryDirectory() as tmp:
            doc = self.diagram()
            svg = '<svg width="1mm" height="1mm" viewBox="0 0 1 1"/>'
            with patch.object(server, "_render_svg", return_value=svg):
                result = server.tool_figure_export_bundle(dict(
                    doc=doc, output_directory=tmp, output_contract={"formats": ["svg"]}))
            self.assertIn("工程画布", result["errors"][0]["fatal"])
            self.assertFalse((Path(tmp) / "figure.svg").exists())

    def test_manifest_failure_cannot_commit_ready_result(self):
        original = server._write_bundle_json
        def fail_manifest(path, data):
            if path.name == "manifest.json" and data["status"] == "ready_for_review":
                raise OSError("manifest full")
            original(path, data)
        with tempfile.TemporaryDirectory() as tmp:
            src, out = Path(tmp) / "sample.csv", Path(tmp) / "delivery"
            src.write_bytes(b"sample,1")
            with patch.object(server, "_write_bundle_json", side_effect=fail_manifest):
                with self.assertRaisesRegex(OSError, "manifest full"):
                    server.tool_figure_export_bundle(dict(
                        doc=self.diagram(), input_source=str(src), output_directory=str(out),
                        output_contract={"formats": ["svg"]}))
            self.assertEqual(json.loads((out / "result.json").read_bytes())["status"], "partial")

    def diagram(self):
        doc = server.tool_figure_create({"title": "synthetic only"})["doc"]
        result = server.tool_figure_schematic({
            "doc": doc,
            "contract": {
                "id": "synthetic-result",
                "nodes": [{"id": "q", "label": "Synthetic question", "role": "question", "evidence": ["note"]}],
                "relations": [],
                "sources": [{"id": "note", "locator": "synthetic note", "version": "v1"}],
            },
        })
        self.assertTrue(result["ok"])
        return result["doc"]

    def test_bundle_reuses_one_validated_svg_only_within_the_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            doc = self.diagram()
            with patch.object(server, "_render_svg", wraps=server._render_svg) as render:
                for i, width in enumerate((130, 155)):
                    doc["canvas"]["width_mm"] = width
                    result = server.tool_figure_export_bundle({
                        "doc": doc, "output_directory": str(Path(tmp) / str(i)),
                        "output_contract": {"formats": ["svg", "pdf", {"format": "png", "dpi": 120}]},
                    })
                    self.assertTrue(result["ok"], result.get("errors"))
                    exports = [a for a in result["artifacts"] if a["role"] == "export"]
                    self.assertEqual({a["format"] for a in exports}, {"svg", "png", "pdf"})
                    self.assertTrue(all(a["decoded"]["decoded"] for a in exports))
                    self.assertEqual(render.call_count, i + 1)
                    path = next(Path(a["path"]) for a in exports if a["format"] == "svg")
                    self.assertAlmostEqual(server._svg_physical_dimensions(path.read_text(encoding="utf8"))[0],
                                           width)

    def test_one_pdf_conversion_in_either_order_and_no_cross_request_reuse(self):
        import svg_export
        doc = self.diagram()
        doc["canvas"]["dpi"] = 72
        hashes = []
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(svg_export, "render_alpha", wraps=svg_export.render_alpha) as mask, \
                patch.object(svg_export, "_open_pdf", wraps=svg_export._open_pdf) as convert:
            for i, formats in enumerate((["pdf", "png", "tiff"], ["png", "tiff", "pdf"])):
                result = server.tool_figure_export_bundle({
                    "doc": doc, "output_directory": str(Path(tmp) / str(i)),
                    "output_contract": {"formats": formats},
                })
                self.assertTrue(result["ok"], result.get("errors"))
                exports = [a for a in result["artifacts"] if a["role"] == "export"]
                self.assertEqual([a["format"] for a in exports], formats)
                self.assertTrue(all(a["decoded"]["decoded"] for a in exports))
                # This text-only schematic uses one mask and one shared output PDF.
                self.assertEqual(mask.call_count, i + 1)
                self.assertEqual(convert.call_count - mask.call_count, i + 1)
                hashes.append({a["format"]: a["sha256"] for a in exports})
            self.assertEqual(hashes[0], hashes[1])

    def test_pdf_reuse_respects_dpi_and_verifies_each_file_independently(self):
        import svg_export
        doc = self.diagram()
        doc["canvas"]["dpi"] = 72
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(svg_export, "render_alpha", wraps=svg_export.render_alpha) as mask, \
                patch.object(svg_export, "_open_pdf", wraps=svg_export._open_pdf) as convert:
            result = server.tool_figure_export_bundle({
                "doc": doc, "output_directory": tmp,
                "output_contract": {"formats": [
                    {"format": "pdf", "expected_sha256": "0" * 64},
                    "png", {"format": "tiff", "dpi": 96},
                ]},
            })
            # Pure vectors are independent of DPI, decoded artifacts are not.
            self.assertEqual(mask.call_count, 1)
            self.assertEqual(convert.call_count - mask.call_count, 1)
            self.assertEqual(result["status"], "partial")
            self.assertEqual([e["format"] for e in result["errors"]], ["pdf"])
            self.assertIn("SHA-256", result["errors"][0]["error"])
            exports = [a for a in result["artifacts"] if a["role"] == "export"]
            self.assertEqual([a["format"] for a in exports], ["png", "tiff"])
            self.assertTrue(all(a["decoded"]["decoded"] for a in exports))
            from PIL import Image
            import math
            for artifact, dpi in zip(exports, (72, 96)):
                with Image.open(artifact["path"]) as image:
                    expected = tuple(math.ceil(doc["canvas"][k]*dpi/25.4 - 1e-12)
                                     for k in ("width_mm", "height_mm"))
                    self.assertEqual(image.size, expected)
                    self.assertAlmostEqual(image.info["dpi"][0], dpi, delta=.05)

    def test_embedded_svg_resamples_at_each_resolution(self):
        import base64
        import svg_export
        start = ('<svg xmlns="http://www.w3.org/2000/svg" width="25mm" height="25mm" '
                 'viewBox="0 0 25 25">')
        inner = start + '<path d="M0 0L23 22" stroke="blue"/></svg>'
        url = "data:image/svg+xml;base64," + base64.b64encode(inner.encode()).decode()
        svg = start + f'<image width="25" height="25" href="{url}"/></svg>'
        bundle = {}
        with tempfile.TemporaryDirectory() as tmp, patch.object(
                svg_export, "_prepare_embedded_svg", wraps=svg_export._prepare_embedded_svg) as render:
            for dpi in (72, 144, 144):
                svg_export.export_svg(svg, {}, Path(tmp)/f"{dpi}.png", "png",
                                      dpi=dpi, _bundle_pdf=bundle)
            self.assertEqual([call.args[1] for call in render.call_args_list], [72, 144])
            self.assertEqual(len(bundle), 1)
            self.assertNotEqual((Path(tmp)/"72.png").read_bytes(), (Path(tmp)/"144.png").read_bytes())

    def test_cached_pdf_cannot_bypass_scope_alpha_or_pixel_limit(self):
        import svg_export
        doc = {"elements": [{"type": "panel", "id": "panel"}]}
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="25mm" height="25mm" '
               'viewBox="0 0 25 25"><rect width="25" height="25" fill="white" '
               'data-canvas-background="true"/><circle cx="10" cy="10" r="3"/></svg>')
        bundle = {}
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(svg_export, "_open_pdf", wraps=svg_export._open_pdf) as convert:
            def write(fmt, **opts):
                svg_export.export_svg(svg, doc, Path(tmp) / ("out." + fmt), fmt,
                                      dpi=72, _bundle_pdf=bundle, **opts)
            write("pdf")
            with patch.object(svg_export, "MAX_OUTPUT_SIDE", 10):
                with self.assertRaisesRegex(ValueError, "安全上限"):
                    write("png")
            write("png", transparent=True)
            from PIL import Image
            with Image.open(Path(tmp) / "out.png") as image:
                self.assertEqual(image.getpixel((0, 0))[3], 0)
            write("pdf", panel_id="panel")
            self.assertEqual(convert.call_count, 3)

    def test_real_exports_contract_fields_hashes_source_and_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "given.csv"
            original = b"group,value\r\nalpha,2\r\nalpha,4\r\n"
            source.write_bytes(original)
            expected_hash = hashlib.sha256(original).hexdigest()
            output = root / "actual-output"
            result = server.tool_figure_export_bundle({
                "doc": self.diagram(), "output_directory": str(output),
                "input_source": [{"path": str(source), "sha256": expected_hash}],
                "output_contract": {
                    "case_id": "synthetic-not-official", "custom_nested": {"retained": 17},
                    "uncertainty": "caller-native uncertainty must remain a string",
                    "apiKey": "never-leak-12345", "model_config_key": "not-a-model", "dpi": 24,
                    "artifacts": [
                        "svg", {"extension": ".png", "dpi": 24}, {"ext": "pdf"}, {"format": "tiff", "dpi": 24}],
                },
                "model_config": {"temperature": 0},
            })
            self.assertTrue(result["ok"])
            self.assertEqual(result["status"], "ready_for_review")
            self.assertTrue((output / "figure.figureproj.json").is_file())
            result_json = json.loads((output / "result.json").read_text(encoding="utf-8"))
            manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(result_json["custom_nested"], {"retained": 17})
            self.assertEqual(result_json["case_id"], "synthetic-not-official")
            self.assertEqual(result_json["uncertainty"], "caller-native uncertainty must remain a string")
            self.assertIsInstance(result_json["audit_uncertainty"], list)
            self.assertEqual(result_json["model"], {"id": None, "config": {"temperature": 0}})
            self.assertIsNone(result_json["human_review"])
            self.assertEqual(result_json["ui_native_result_status"], "not_observed")
            self.assertEqual(source.read_bytes(), original)
            self.assertEqual(result_json["source"][0]["actual_sha256"], expected_hash)
            self.assertFalse(result_json["source"][0]["content_copied"])
            self.assertFalse((output / "given.csv").exists())
            self.assertEqual(len(result_json["artifacts"]), 6)
            self.assertIn("version", result_json)
            for artifact in result_json["artifacts"]:
                path = Path(artifact["path"])
                self.assertTrue(path.parent.samefile(output), artifact)
                self.assertTrue(path.is_file(), artifact)
                self.assertRegex(artifact["sha256"], r"^[a-f0-9]{64}$")
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), artifact["sha256"])
                self.assertGreater(path.stat().st_size, 0)
            formats = {item["format"] for item in result_json["artifacts"]}
            self.assertIn("figureproj.json", formats)
            self.assertTrue({"svg", "png", "pdf", "tiff"}.issubset(formats))
            for path, fmt in [(output / "figure.png", "PNG"), (output / "figure.tiff", "TIFF")]:
                from PIL import Image
                with Image.open(path) as image:
                    self.assertEqual(image.format, fmt)
                    self.assertGreater(image.width, 0)
                    self.assertAlmostEqual(float(image.info["dpi"][0]), 24, delta=0.05)
            import pypdfium2
            pdf = pypdfium2.PdfDocument(str(output / "figure.pdf"))
            try:
                self.assertGreaterEqual(len(pdf), 1)
                self.assertTrue(pdf[0].get_textpage().get_text_range().strip())
                box = pdf[0].get_mediabox()
                self.assertAlmostEqual(box[2] - box[0], 120 * 72 / 25.4, delta=0.2)
            finally:
                pdf.close()
            decoded = {item["format"]: item["decoded"] for item in result_json["artifacts"] if item.get("decoded")}
            self.assertEqual(decoded["png"]["mime_type"], "image/png")
            self.assertEqual(decoded["pdf"]["mime_type"], "application/pdf")
            self.assertTrue(decoded["pdf"]["text_available"])
            svg = (output / "figure.svg").read_text(encoding="utf-8")
            self.assertIn("<text", svg)
            self.assertNotIn("<image", svg)
            for text in (manifest, result_json, svg):
                self.assertNotIn("never-leak-12345", json.dumps(text) if not isinstance(text, str) else text)
            self.assertEqual(manifest["status"], "ready_for_review")
            self.assertNotIn("DeepSeek", json.dumps(result_json["model"]))

    def test_missing_source_and_unknown_extension_stay_partial(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "partial"
            result = server.tool_figure_export_bundle({
                "doc": self.diagram(), "output_directory": str(output),
                "output_contract": {"formats": ["unfamiliar-extension"], "unknown_result_field": ["preserved"]},
                "input_source": [str(Path(tmp) / "missing-paper.pdf")],
            })
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["unknown_result_field"], ["preserved"])
            self.assertTrue((output / "figure.figureproj.json").is_file())
            self.assertTrue((output / "lineage.json").is_file())
            self.assertFalse((output / "figure.unfamiliar-extension").exists())
            self.assertTrue(result["errors"])
            self.assertTrue(any("SOURCE" in check["code"] for check in result["checks"] if "code" in check))
            self.assertTrue(any("paper" in item or "SOURCE" in item for item in result["uncertainty"]))
            self.assertIsNone(result["human_review"])

    def test_bad_directory_contract_and_approved_chart_data_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            file_boundary = root / "not-a-directory"
            file_boundary.write_text("do not overwrite", encoding="utf-8")
            with self.assertRaises(server.ToolError):
                server.tool_figure_export_bundle({"doc": self.diagram(), "output_directory": str(file_boundary)})
            self.assertEqual(file_boundary.read_text(encoding="utf-8"), "do not overwrite")
            self.assertFalse((root / "result.json").exists())
            with self.assertRaises(server.ToolError):
                server.tool_figure_export_bundle({"doc": self.diagram(), "output_directory": "  "})
            raw = root / "rows.csv"
            raw.write_text("arm,response\ncontrol,2\ncontrol,4\n", encoding="utf-8")
            raw_before = raw.read_bytes()
            direct = server.bcall("data.parse_csv", text=raw_before.decode("utf-8"))
            doc = server.tool_figure_create_chart({
                "doc": server.tool_figure_create({})["doc"], "chart_type": "bar",
                "data": {"inline": direct},
            })
            element = next(item for item in doc["doc"]["elements"] if item["type"] == "chart")
            mapping = json.dumps(element["chart"]["mapping"], sort_keys=True)
            result = server.tool_figure_apply_edits({
                "doc": doc["doc"],
                "ops": [{"op": "set_chart_data", "targets": [element["id"]],
                         "data": {"columns": ["arm", "response"], "rows": [["changed", 10]]}}],
            })
            self.assertFalse(result["ok"])
            self.assertTrue(result["errors"])
            self.assertEqual(raw.read_bytes(), raw_before)
            chart = next(item for item in result["doc"]["elements"] if item["type"] == "chart")
            self.assertEqual(json.dumps(chart["chart"]["mapping"], sort_keys=True), mapping)
            self.assertEqual(chart["chart"]["data"]["inline"], direct)


if __name__ == "__main__":
    unittest.main()
