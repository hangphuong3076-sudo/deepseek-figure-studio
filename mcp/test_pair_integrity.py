"""Bound pairs: check the actual labels, repair deliberately and verify all export routes."""

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

import server
import viewer
from pair_data import preview_pair

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pair_samples import sample


def item(doc, key):
    return next(e for e in doc["elements"] if e["id"] == key)


class PairIntegrity(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        sample(self.folder)

    def preview(self, dsf=True, previous=None):
        def upload(name):
            return dict(name=name, text=(self.folder / name).read_text(encoding="utf8"))

        body = dict(
            recipe="kinetics_dsf" if dsf else "her_raman",
            left=upload("kinetics.csv" if dsf else "her_polarization.csv"),
            right=upload("dsf.csv" if dsf else "raman_ru_nc.txt"),
        )
        if previous is not None:
            body["previous_doc"] = previous
        elif dsf:
            body["reference_group"] = "WT"
        return preview_pair(server, body)["doc"]

    def test_clean_pairs_have_usable_panel_anchors(self):
        for dsf in (False, True):
            doc = self.preview(dsf)
            result = server.tool_figure_check(dict(doc=doc))
            self.assertTrue(result["ok"], result["warnings"])
            self.assertEqual(result["annotations"]["status"], "pass")
            self.assertEqual([a["label"] for a in doc["anchors"]], ["a", "b"])
            bound = [key for anchor in doc["anchors"] for key in anchor["element_ids"]]
            self.assertCountEqual(bound, [e["id"] for e in doc["elements"]])

    def rejects(self, doc, code):
        for fmt in ("svg", "png", "pdf"):
            target = self.folder / ("conflict." + fmt)
            with self.assertRaisesRegex(server.ToolError, code):
                server.tool_figure_export(dict(doc=doc, format=fmt, out_path=str(target)))
            self.assertFalse(target.exists())
        with self.assertRaisesRegex(server.ToolError, code):
            server.tool_figure_export_bundle(
                dict(doc=doc, output_directory=str(self.folder / "bundle"))
            )
        feedback = server._run_tool(
            "figure_export_bundle", dict(doc=doc, output_directory=str(self.folder / "bundle"))
        )
        self.assertEqual(feedback["error_code"], code)
        self.assertFalse(feedback["retry_unchanged"])
        self.assertEqual(
            feedback["next_action"],
            (
                "review_pair_annotations"
                if code == "PAIR_ANNOTATION_CONFLICT"
                else "undo_or_refresh_pair"
            ),
        )
        self.assertFalse((self.folder / "bundle").exists())
        handler = object.__new__(viewer.ViewerHandler)
        for folder in (True, False):
            with self.assertRaisesRegex(ValueError, code):
                handler._export_common(dict(doc=doc, format="svg"), folder)

    def test_lost_minus_and_sd_mislabel_can_be_repaired_in_one_history_entry(self):
        doc = self.preview()
        original = copy.deepcopy(doc)
        item(doc, "note-a")["text"] = "Mean ± SEM (n = 3)"
        item(doc, "note-b")["text"] = "ΔTm (K142A − WT) = 6.50 °C"
        incorrect = copy.deepcopy(doc)
        self.rejects(doc, "PAIR_ANNOTATION_CONFLICT")
        check = server.tool_figure_check(dict(doc=doc))
        self.assertFalse(check["ok"])
        ops = check["annotations"]["repair_ops"]
        self.assertCountEqual([op["targets"][0] for op in ops], ["note-a", "note-b"])
        self.assertEqual(doc, incorrect)
        fixed = server.tool_figure_apply_edits(dict(doc=doc, ops=ops))["doc"]
        self.assertEqual(len(fixed["history"]), len(doc["history"]) + 1)
        self.assertTrue(server.tool_figure_check(dict(doc=fixed))["ok"])
        for key in ("note-a", "note-b"):
            for field in ("style", "transform", "text"):
                self.assertEqual(item(fixed, key)[field], item(original, key)[field])
        target = self.folder / "fixed.svg"
        server.tool_figure_export(dict(doc=fixed, format="svg", out_path=str(target)))
        self.assertIn("-6.50 °C", target.read_text(encoding="utf8"))

    def test_wrong_peak_and_guide_must_be_refreshed_separately(self):
        doc = self.preview(False)
        item(doc, "peak-G")["text"] = "G  1633"
        self.rejects(doc, "PAIR_ANNOTATION_CONFLICT")
        item(doc, "plot-b")["chart"]["presentation"]["pair"]["rawLabel"] = "Raw ID/IG = 0.1234"
        self.rejects(doc, "PAIR_GUIDE_CONFLICT")
        check = server.tool_figure_check(dict(doc=doc))
        self.assertEqual(check["annotations"]["repairable"], ["peak-G"])
        # Regenerating from the measurements must remain possible when only labels are wrong.
        fresh = self.preview(False, previous=doc)
        self.assertEqual(item(fresh, "peak-G")["text"], "G  1594")
        self.assertTrue(server.tool_figure_check(dict(doc=fresh))["ok"])

    def test_custom_wording_is_not_silently_overwritten(self):
        doc = self.preview(False)
        item(doc, "note-b")["text"] = "See caption"
        check = server.tool_figure_check(dict(doc=doc))["annotations"]
        self.assertEqual(check["status"], "needs_review")
        self.assertEqual(check["repair_ops"], [])
        response = server.tool_figure_export(
            dict(doc=doc, format="svg", out_path=str(self.folder / "custom.svg"))
        )
        self.assertTrue(response["ok"])
        self.assertEqual(response["annotations"]["status"], "needs_review")
        self.assertIn("See caption", Path(response["path"]).read_text(encoding="utf8"))
        output = server.tool_figure_export_bundle(
            dict(doc=doc, output_directory=str(self.folder / "custom"))
        )
        self.assertTrue(
            any(
                c["name"] == "pair_annotations" and c["status"] == "needs_review"
                for c in output["checks"]
            )
        )

    def test_stale_data_never_offers_old_values_as_repairs(self):
        doc = self.preview(True)
        item(doc, "note-b")["text"] = "ΔTm = 6.50 °C"
        item(doc, "plot-a")["chart"]["data"]["inline"]["rows"][0][1] += 1
        self.rejects(doc, "PAIR_DATA_CHANGED")
        result = server.tool_figure_check(dict(doc=doc))
        self.assertFalse(result["ok"])
        self.assertNotIn("annotations", result)


if __name__ == "__main__":
    unittest.main()
