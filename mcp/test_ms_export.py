import json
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
        cls.viewer = _ViewerServer(os.environ["FIGURE_DATA_DIR"])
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

    def export_svg(self, doc):
        request = urllib.request.Request(
            self.viewer.base + "/api/export",
            data=json.dumps({"doc": doc, "format": "svg"}, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                self.assertIn("image/svg+xml", response.headers.get("Content-Type", ""))
                return response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            self.fail("viewer export HTTP %d: %s" % (exc.code, exc.read().decode("utf-8", "replace")))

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
