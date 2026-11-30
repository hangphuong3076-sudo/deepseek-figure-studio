import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from py import docio


class ProjectCompactionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="figure-docio-")
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "sample.figureproj.json"
        dataset = [{"x": i, "y": "value-%d" % i} for i in range(5000)]
        self.doc = {
            "id": "doc-compaction",
            "schema_version": "1.0",
            "title": "Compaction test",
            "canvas": {"width_mm": 210, "height_mm": 297, "unit": "mm",
                       "dpi": 300, "background": "#FFFFFF"},
            "elements": [],
            "anchors": [],
            "meta": {"created": "2026-01-01T00:00:00Z",
                     "updated": "2026-01-01T00:00:00Z"},
            "inline_dataset": dataset,
            "history": [{
                "rev": 1, "ts": "2026-01-01T00:00:01Z",
                "label": "Import inline dataset",
                "ops": [{"op": "import", "value": dataset}],
            }],
        }
        self.doc = docio.capture_history_origin(self.doc, content_rev=0)

    def test_save_load_deduplicates_large_history_value(self):
        docio.save_project(self.doc, str(self.path))
        stored = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertIn("blobs", stored)
        self.assertLess(self.path.stat().st_size, 1_000_000)
        self.assertEqual(docio.load_project(str(self.path))["doc"], self.doc)
        self.assertEqual(self.doc["history"][0]["ops"][0]["value"],
                         stored["blobs"][next(iter(stored["blobs"]))])

    def test_old_pretty_project_without_blobs_loads(self):
        project = docio.project_from_doc(self.doc)
        project["history"][0]["ops"] = [{"op": "keep"}]
        self.path.write_text(json.dumps(project, ensure_ascii=False, indent=2),
                             encoding="utf-8")
        expected = dict(self.doc)
        expected["history"] = project["history"]
        self.assertEqual(docio.load_project(str(self.path))["doc"], expected)


class RealProjectCompactionTest(unittest.TestCase):
    def test_temp_copy_is_smaller_after_compact_save(self):
        source = os.environ.get("FIGURE_COMPACTION_COPY")
        if not source:
            self.skipTest("FIGURE_COMPACTION_COPY is not set")
        before = Path(source).stat().st_size
        started = time.perf_counter()
        doc = docio.load_project(source)["doc"]
        load_seconds = time.perf_counter() - started
        with tempfile.TemporaryDirectory(prefix="figure-real-compaction-") as directory:
            output = Path(directory) / "resaved.figureproj.json"
            started = time.perf_counter()
            docio.save_project(doc, str(output))
            save_seconds = time.perf_counter() - started
            after = output.stat().st_size
            self.assertLess(after, before)
            print("real-copy bytes: %d -> %d; load=%.3fs save=%.3fs" %
                  (before, after, load_seconds, save_seconds))


if __name__ == "__main__":
    unittest.main()
