"""Delivery must stay incomplete until the final files match this run."""

import json
from hashlib import sha256
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import server
from pair_data import load_previous
from pair_review import measurement_hash


class PairDelivery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts"), *sys.path]):
            from pair_samples import sample
        sample(self.root)
        self.left = self.root / "her_polarization.csv"
        self.out = self.root / "out"
        self.args = dict(recipe="her_raman", left_path=str(self.left),
                         right_path=str(self.root / "raman_ru_nc.txt"),
                         output_directory=str(self.out))

    def read(self, name):
        return json.loads((self.out / name).read_bytes())

    def assert_incomplete(self, outcome):
        self.assertFalse(outcome["ok"])
        self.assertNotIn("delivery_files", outcome)
        self.assertEqual(outcome["error_code"], "PAIR_DELIVERY_INCOMPLETE")
        self.assertFalse(outcome["retry_unchanged"])
        for file in ("pair.json", "manifest.json", "result.json"):
            self.assertEqual(self.read(file)["status"], "partial")
        with self.assertRaises(ValueError):
            load_previous(self.out / "pair.json")

    def test_source_saved_during_reader_copy_cannot_pass(self):
        def changed(*args):
            self.left.write_bytes(self.left.read_bytes() + b"\n")
        with patch("pair_data._reader_copy", side_effect=changed):
            result = server.tool_figure_data_pair(self.args)
        self.assert_incomplete(result)
        self.assertIn(self.left.name, result["error"])
        self.assertIn("来源", self.read("result.json")["errors"][-1]["fatal"])

    def test_outlines_keep_primary_replay_and_are_checked_at_commit(self):
        import pair_data
        plain = server.tool_figure_data_pair(self.args)
        self.assertTrue(plain["ok"])
        self.assertNotIn("svg_outline", plain)
        self.assertNotIn("draw_document", plain)
        self.out = self.root / "portable"
        params = dict(self.args, output_directory=str(self.out), outline_svg=True)
        result = server.tool_figure_data_pair(params)
        self.assertTrue(result["ok"])
        self.assertEqual(result["replay"], plain["replay"])
        detail = result["svg_outline"]
        self.assertNotIn("draw_document", result)
        self.assertFalse((self.out / "figure.draw.fodg").exists())
        self.assertEqual(detail["status"], "matched_text_outlines")
        digest = sha256((self.out / "figure.outlined.svg").read_bytes()).hexdigest()
        for name in ("pair.json", "manifest.json", "result.json"):
            record = self.read(name)
            self.assertEqual(record["svg_outline"]["sha256"], digest)
            if name != "pair.json":
                self.assertEqual([a["sha256"] for a in record["artifacts"]
                                  if a["role"] == "outlined_copy"], [digest])

        self.out = self.root / "changed"
        original = pair_data._outline_copy

        def changed(*args):
            entry = original(*args)
            Path(entry["path"]).write_bytes(b"changed")
            return entry

        with patch("pair_data._outline_copy", side_effect=changed):
            result = server.tool_figure_data_pair(dict(params, output_directory=str(self.out)))
        self.assert_incomplete(result)
        self.assertIn("figure.outlined.svg", result["error"])

    def test_draw_titles_match_paths_and_artifact_hashes(self):
        from base64 import b64decode
        import xml.etree.ElementTree as ET
        from pair_draw import draw_copy
        result = server.tool_figure_data_pair(dict(self.args, draw_document=True))
        self.assertTrue(result["ok"])
        self.assertCountEqual(result["delivery_files"], [p.name for p in self.out.iterdir()])
        self.assertIn("figure.draw.fodg", result["delivery_files"])
        detail = result["draw_document"]
        data = (self.out / "figure.draw.fodg").read_bytes()
        outline = (self.out / "figure.outlined.svg").read_bytes()
        self.assertEqual(detail["sha256"], sha256(data).hexdigest())
        self.assertEqual(detail["outline_sha256"], sha256(outline).hexdigest())
        self.assertEqual(draw_copy(outline, result["svg_outline"]), (data, detail))
        with self.assertRaises(ValueError):
            draw_copy(outline + b" ", result["svg_outline"])
        frames = ET.fromstring(data).findall(".//{*}frame")
        titles = []
        for frame in frames:
            payload = frame.findtext(".//{*}binary-data")
            layer = ET.fromstring(b64decode(payload, validate=True))
            names = [p.get("aria-label") for p in layer.iter() if "aria-label" in p.attrib]
            title = frame.findtext("{*}title")
            self.assertEqual(names, [title] if title else [])
            if title:
                titles.append(title)
            if any("clip-path" in n.attrib for n in layer.iter()):
                self.assertIsNotNone(layer.find(".//{*}clipPath"))
        self.assertEqual(titles, [p.get("aria-label") for p in ET.fromstring(outline).iter()
                                  if p.get("aria-label")])
        self.assertEqual(detail["labels"], len(titles))
        for name in ("pair.json", "manifest.json", "result.json"):
            record = self.read(name)
            self.assertEqual(record["draw_document"], detail)
            if name != "pair.json":
                self.assertEqual([a["sha256"] for a in record["artifacts"]
                                  if a["role"] == "draw_copy"], [detail["sha256"]])

    def test_draw_export_names_come_from_the_objects_own_verified_titles(self):
        import xml.etree.ElementTree as ET
        with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts"), *sys.path]):
            from draw_labels import restore, SVG
        result = server.tool_figure_data_pair(dict(self.args, draw_document=True))
        self.assertTrue(result["ok"])
        saved = self.root / "saved.svg"
        output = self.root / "accessible.svg"
        source = ET.fromstring((self.out / "figure.outlined.svg").read_bytes())
        page = ET.Element(SVG + "svg", source.attrib)
        names = [n.get("aria-label") for n in source.iter() if n.get("aria-label")]
        for label in names:
            group = ET.SubElement(page, SVG + "g", {"class": "Graphic"})
            ET.SubElement(group, SVG + "title").text = label + "\n  "
            ET.SubElement(group, SVG + "path", {"d": "M0 0L1 1"})
        saved.write_bytes(ET.tostring(page, encoding="utf-8"))
        self.assertEqual(restore(self.out, saved, output), len(names))
        restored = ET.fromstring(output.read_bytes())
        self.assertEqual([g.get("aria-label") for g in restored], names)
        self.assertTrue(all(g.get("role") == "img" for g in restored))
        with self.assertRaises(FileExistsError):
            restore(self.out, saved, output)
        page[0][0].text = "another sample"
        saved.write_bytes(ET.tostring(page, encoding="utf-8"))
        with self.assertRaisesRegex(ValueError, "标题"):
            restore(self.out, saved, self.root / "wrong.svg")
        self.assertFalse((self.root / "wrong.svg").exists())

    def test_draw_failure_never_claims_a_document_or_overwrites_a_file(self):
        from pair_data import _draw_copy, build_pair
        for option in (dict(draw_document="yes"), dict(draw_document=True, outline_svg=False)):
            with self.assertRaisesRegex(ValueError, "draw_document"):
                build_pair(server, dict(self.args, **option))
        self.assertFalse(self.out.exists())
        with patch("pair_fonts.outlined_copy", side_effect=ValueError("changed ink")):
            result = server.tool_figure_data_pair(dict(self.args, draw_document=True))
        self.assertTrue(result["ok"])
        self.assertEqual(result["draw_document"]["reason"], "verification_failed")
        self.assertNotIn("figure.draw.fodg", result["delivery_files"])
        self.assertCountEqual(result["delivery_files"], [p.name for p in self.out.iterdir()])
        self.assertFalse(any(a["role"] == "draw_copy" for a in self.read("result.json")["artifacts"]))
        target = self.out / "figure.draw.fodg"
        target.write_bytes(b"existing")
        (self.out / "figure.outlined.svg").write_bytes(b"test")
        result["svg_outline"] = dict(status="matched_text_outlines", name="figure.outlined.svg")
        with patch("pair_draw.draw_copy", return_value=(b"new", {"name": target.name})):
            self.assertIsNone(_draw_copy(server, self.out, result))
        self.assertEqual(target.read_bytes(), b"existing")
        self.assertEqual(result["draw_document"]["reason"], "write_failed")

    def test_outline_failure_is_optional_and_never_overwrites_files(self):
        from pair_data import _outline_copy
        with patch("pair_fonts.outlined_copy", side_effect=ValueError("changed ink")):
            result = server.tool_figure_data_pair(dict(self.args, outline_svg=True))
        self.assertTrue(result["ok"])
        self.assertEqual(result["svg_outline"]["reason"], "verification_failed")
        self.assertFalse(any(a["role"] == "outlined_copy" for a in self.read("result.json")["artifacts"]))
        path = self.out / "figure.outlined.svg"
        path.write_bytes(b"existing")
        with patch("pair_fonts.outlined_copy", return_value=(b"new", {"name": path.name})):
            self.assertIsNone(_outline_copy(server, "", self.out, result))
        self.assertEqual(path.read_bytes(), b"existing")
        self.assertEqual(result["svg_outline"]["reason"], "write_failed")

    def test_source_saved_between_table_read_and_first_bundle_digest(self):
        export = server.tool_figure_export_bundle

        def change_before_export(*args, **kwargs):
            self.left.write_bytes(self.left.read_bytes() + b"\n")
            return export(*args, **kwargs)

        with patch.object(server, "tool_figure_export_bundle", side_effect=change_before_export):
            result = server.tool_figure_data_pair(self.args)
        self.assert_incomplete(result)
        self.assertIn("读表", result["error"])
        self.assertIs(self.read("result.json")["sources"][0]["hash_match"], False)

    def test_audit_file_changed_after_manifest_is_not_blessed(self):
        write = server._write_bundle_json

        def change_after_write(path, record):
            write(path, record)
            if path.name == "manifest.json" and record["status"] == "ready_for_review":
                (self.out / "content_map.csv").write_bytes(b"changed")

        with patch.object(server, "_write_bundle_json", side_effect=change_after_write):
            result = server.tool_figure_data_pair(self.args)
        self.assert_incomplete(result)
        self.assertIn("content_map.csv", result["error"])
        self.assertNotIn("content_map.csv", [item["name"] for item in self.read("result.json")["artifacts"]])

    def test_result_removed_during_last_write_cannot_be_advertised(self):
        write = server._write_bundle_json

        def remove_marker(path, record):
            write(path, record)
            if path.name == "result.json" and record["status"] == "ready_for_review":
                path.unlink()

        with patch.object(server, "_write_bundle_json", side_effect=remove_marker):
            result = server.tool_figure_data_pair(self.args)
        self.assert_incomplete(result)
        self.assertIn("result.json", result["error"])

    def test_interrupted_commit_does_not_leave_a_reusable_success(self):
        write = server._write_bundle_json

        def fail_marker(path, record):
            if path.name == "result.json" and record["status"] == "ready_for_review":
                raise PermissionError("marker locked")
            write(path, record)

        with patch.object(server, "_write_bundle_json", side_effect=fail_marker):
            result = server.tool_figure_data_pair(self.args)
        self.assert_incomplete(result)
        self.assertEqual(self.read("result.json")["artifacts"], self.read("manifest.json")["artifacts"])

    def test_bundle_recipe_must_match_commit_but_standalone_recipe_still_loads(self):
        report = server.tool_figure_data_pair(self.args)
        self.assertTrue(report["ok"])
        recipe = self.out / "pair.json"
        data = recipe.read_bytes()
        side = self.root / "pair.json"
        side.write_bytes(data)
        self.assertEqual(load_previous(side), load_previous(recipe))
        recipe.write_bytes(data + b"\n")
        with self.assertRaisesRegex(ValueError, "最终交付记录不符"):
            load_previous(recipe)
        recipe.write_bytes(data)
        marker = self.read("result.json")
        marker["status"] = "partial"
        server._write_bundle_json(self.out / "result.json", marker)
        with self.assertRaisesRegex(ValueError, "交付未完成"):
            load_previous(recipe)

    def test_optional_write_failure_keeps_main_artifacts_and_warns(self):
        from pair_data import _reader_copy
        svg = "<svg>组甲</svg>"
        pdf = b"pdf"
        (self.root / "figure.pdf").write_bytes(pdf)
        report = dict(replay=dict(outputs=dict(pdf=sha256(pdf).hexdigest(),
                                               svg=sha256(svg.encode()).hexdigest())), warnings=[])
        with patch("pair_fonts.compatible_copy", return_value=(b"svg", {"name": "figure.compat.svg"})), \
                patch.object(server, "_atomic_output", side_effect=PermissionError("locked")):
            self.assertIsNone(_reader_copy(server, svg, self.root, report))
        self.assertEqual(report["svg_compatibility"]["reason"], "write_failed")
        self.assertIn("PDF", report["warnings"][0])
        self.assertFalse((self.root / "figure.compat.svg").exists())

    def test_old_clean_unit_report_cannot_bypass_new_rules(self):
        self.assertTrue(server.tool_figure_data_pair(self.args)["ok"])
        doc = self.read("figure.figureproj.json")["doc"]
        # Emulate a formerly accepted project, including its original fingerprint.
        meta = doc["meta"]
        meta["pair_bindings"]["left"][1] = "A (10 A/m²/kg)"
        meta["pair_measurements_v1"] = measurement_hash(doc)
        meta["pair_semantics"].pop("axis_warnings", None)
        target = self.root / "old.svg"
        result = server._run_tool("figure_export", dict(doc=doc, format="svg", out_path=str(target)))
        self.assertEqual(result.get("error_code"), "PAIR_UNIT_CONFLICT")
        self.assertFalse(target.exists())
