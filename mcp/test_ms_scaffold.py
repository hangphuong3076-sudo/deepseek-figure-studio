import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import numpy as np


HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "py"))

import ms
from ms import store


def sample_scans():
    return {
        "rt_min": np.array([1.2, 1.4], dtype=np.float64),
        "ms_level": np.array([1, 2], dtype=np.int8),
        "polarity": np.array([1, 0], dtype=np.int8),
        "centroided": np.array([True, False], dtype=bool),
        "offsets": np.array([0, 3, 5], dtype=np.int64),
        "mz": np.array([30.0, 10.0, 20.0, 40.0, 35.0], dtype=np.float64),
        "intensity": np.array([3.0, 1.0, 2.0, 4.0, 5.0], dtype=np.float64),
        "precursor_mz": np.array([np.nan, 40.0], dtype=np.float64),
    }


class ScanStoreTests(unittest.TestCase):
    def test_validate_capture_load_and_idempotence(self):
        scans = sample_scans()
        normalized = store.validate_scans(scans)
        np.testing.assert_array_equal(normalized["mz"], [10.0, 20.0, 30.0, 35.0, 40.0])
        np.testing.assert_array_equal(normalized["intensity"], [1.0, 2.0, 3.0, 5.0, 4.0])
        np.testing.assert_array_equal(store.scan(normalized, 0)[0], [10.0, 20.0, 30.0])

        sha256 = "a" * 64
        with tempfile.TemporaryDirectory(prefix="ms-cache-test-") as data_dir:
            dataset = {"source": {"sha256": sha256}, "ms_scans": scans}
            self.assertIs(store.capture(dataset, data_dir), dataset)
            self.assertNotIn("ms_scans", dataset)
            self.assertEqual(dataset["ms_store"], {
                "schema": "ms-scans/1",
                "sha256": sha256,
                "scan_count": 2,
                "point_count": 5,
                "ms_levels": [1, 2],
                "polarities": [0, 1],
                "centroided": "mixed",
                "rt_range_min": [1.2, 1.4],
            })
            cache_path = Path(data_dir) / "ms_cache" / (sha256 + ".npz")
            saved = cache_path.read_bytes()
            loaded = store.load(data_dir, sha256)
            np.testing.assert_array_equal(loaded["mz"], normalized["mz"])
            np.testing.assert_array_equal(store.scan(loaded, 1)[1], [5.0, 4.0])

            store.capture(dataset, data_dir)
            self.assertEqual(cache_path.read_bytes(), saved)
            store.capture({"source": {"sha256": sha256}, "ms_scans": scans}, data_dir)
            self.assertEqual(cache_path.read_bytes(), saved)

    def test_rejects_bad_offsets_values_and_hashes(self):
        scans = sample_scans()
        scans["offsets"] = np.array([0, 4, 3], dtype=np.int64)
        with self.assertRaisesRegex(ValueError, "offsets"):
            store.validate_scans(scans)

        scans = sample_scans()
        scans["offsets"] = np.array([0, 2**63, 5], dtype=np.uint64)
        with self.assertRaisesRegex(ValueError, "整数值超出范围"):
            store.validate_scans(scans)

        scans = sample_scans()
        scans["mz"][0] = np.nan
        with self.assertRaisesRegex(ValueError, "m/z"):
            store.validate_scans(scans)

        scans = sample_scans()
        scans["rt_min"][0] = np.inf
        with self.assertRaisesRegex(ValueError, "保留时间"):
            store.validate_scans(scans)

        scans = sample_scans()
        scans["intensity"][0] = -1
        with self.assertRaisesRegex(ValueError, "强度"):
            store.validate_scans(scans)

        with tempfile.TemporaryDirectory(prefix="ms-cache-test-") as data_dir:
            with self.assertRaisesRegex(ValueError, "64 位"):
                store.load(data_dir, "../unsafe")
            with self.assertRaisesRegex(LookupError, "质谱扫描缓存不存在"):
                store.load(data_dir, "b" * 64)

    def test_route_registration_dispatch_and_unknown_name(self):
        name = "__test_scaffold_route__"
        previous = ms.ROUTES.pop(name, None)

        def restore_route():
            ms.ROUTES.pop(name, None)
            if previous is not None:
                ms.ROUTES[name] = previous

        self.addCleanup(restore_route)

        def handler(body, ctx):
            return {"value": body["value"], "data_dir": str(ctx["data_dir"])}

        ms.route(name)(handler)
        with self.assertRaisesRegex(ValueError, "已注册"):
            ms.route(name)(handler)
        result = ms.dispatch(name, {"value": 3}, {"data_dir": Path("cache")})
        self.assertEqual(result, {"value": 3, "data_dir": "cache"})
        with self.assertRaisesRegex(ValueError, "必须是 JSON 对象"):
            ms.dispatch(name, [], {})
        with self.assertRaisesRegex(LookupError, "未找到质谱接口：missing"):
            ms.dispatch("missing", {}, {})


class ViewerApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._old_data_dir = os.environ.get("FIGURE_DATA_DIR")
        cls._temp_data_dir = tempfile.mkdtemp(prefix="ms-scaffold-viewer-")
        os.environ["FIGURE_DATA_DIR"] = cls._temp_data_dir
        try:
            import viewer
            cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), viewer.ViewerHandler)
            cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
            cls.thread.start()
        except Exception:
            if cls._old_data_dir is None:
                os.environ.pop("FIGURE_DATA_DIR", None)
            else:
                os.environ["FIGURE_DATA_DIR"] = cls._old_data_dir
            shutil.rmtree(cls._temp_data_dir, ignore_errors=True)
            raise

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=5)
        if cls._old_data_dir is None:
            os.environ.pop("FIGURE_DATA_DIR", None)
        else:
            os.environ["FIGURE_DATA_DIR"] = cls._old_data_dir
        shutil.rmtree(cls._temp_data_dir, ignore_errors=True)

    def request(self, path, body, content_type="application/json", headers=None):
        request_headers = {"Content-Type": content_type}
        request_headers.update(headers or {})
        request = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.httpd.server_address[1], path),
            data=body, headers=request_headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_ms_unknown_route_and_content_type_guard(self):
        status, response = self.request(
            "/api/ms/not-installed", b"{}", content_type="text/plain")
        self.assertEqual(status, 415, response)

        status, response = self.request("/api/ms/not-installed", b"{}")
        self.assertEqual(status, 404, response)
        self.assertEqual(response, {
            "ok": False, "error": "未找到质谱接口：not-installed"})

    def test_existing_instrument_open_still_works(self):
        fixture = HERE / "fixtures" / "instruments" / "autosorb_18850109.txt"
        raw = fixture.read_bytes()
        status, response = self.request(
            "/api/instrument/open", raw, content_type="application/octet-stream",
            headers={"X-Instrument-File-Name": fixture.name})
        self.assertEqual(status, 200, response)
        self.assertEqual(response["dataset"]["format_id"], "autosorb_text")
        self.assertEqual(response["dataset"]["technique"], "bet")


if __name__ == "__main__":
    unittest.main()
