"""Exercise viewer writes with a real filesystem and no HTTP listener."""
import hashlib
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

import server
import viewer


class ViewerExportRace(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.exports = root / "exports"
        self.exports.mkdir()
        location = patch.object(viewer.FIGPATHS, "data_dir", return_value=root)
        location.start()
        self.addCleanup(location.stop)
        self.doc = server.tool_figure_create(dict(title="test", width_mm=120, height_mm=90))["doc"]

    def export(self, width):
        doc = dict(self.doc, canvas=dict(self.doc["canvas"], width_mm=width))
        h = object.__new__(viewer.ViewerHandler)
        h.client_address = ("127.0.0.1", 0)
        h._send_json = Mock()
        h._handle_export_to_dir(dict(doc=doc, format="svg", filename="duo.svg"))
        reply = h._send_json.call_args.args[0]
        self.assertTrue(reply["ok"])
        return Path(reply["path"])

    def test_simultaneous_writes_return_their_own_complete_files(self):
        gate = threading.Barrier(2)
        write = viewer.DOCIO.atomic_write
        intended = threading.local()

        def pause(path, data):
            intended.digest = hashlib.sha256(data).digest()
            gate.wait(timeout=10)
            return write(path, data)

        def run(width):
            path = self.export(width)
            return path.name, intended.digest

        (self.exports / "duo.svg").write_bytes(b"previous")
        with patch.object(viewer.DOCIO, "atomic_write", side_effect=pause):
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(run, (120, 130)))
        self.assertEqual({k for k, _ in results}, {"duo-1.svg", "duo-2.svg"})
        self.assertEqual(len({v for _, v in results}), 2)
        for name, digest in results:
            self.assertEqual(hashlib.sha256((self.exports / name).read_bytes()).digest(), digest)
        self.assertEqual((self.exports / "duo.svg").read_bytes(), b"previous")
        self.assertEqual(len(list(self.exports.iterdir())), 3)

    def test_interrupted_write_leaves_no_reservation_or_partial_result(self):
        with patch.object(viewer.DOCIO, "atomic_write", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.export(120)
        self.assertEqual(list(self.exports.iterdir()), [])
