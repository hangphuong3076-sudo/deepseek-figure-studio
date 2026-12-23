"""Build compatibility checks using real handlers and no network."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import server
import viewer
import build_identity as identity


class BuildIdentityTests(unittest.TestCase):
    def test_changed_input_or_missing_install_cannot_match(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "mcp").mkdir()
            descriptor = root / "mcp/build-files.json"
            descriptor.write_text('{"build_protocol":1,"files":["core"]}', encoding="utf8")
            self.assertIsNone(identity.fingerprint(root))
            core = root / "core"
            core.write_bytes(b"a")
            first = identity.fingerprint(root)
            self.assertRegex(first, r"^[a-f0-9]{20}$")
            (root / "current.figureproj.json").write_bytes(b"local")
            self.assertEqual(identity.fingerprint(root), first)
            core.write_bytes(b"b")
            self.assertNotEqual(identity.fingerprint(root), first)
            descriptor.write_text('{"build_protocol":1,"files":["../core"]}', encoding="utf8")
            self.assertIsNone(identity.fingerprint(root))
        with patch.dict(identity.BUILD, build_id=None):
            self.assertFalse(identity.matches(dict(identity.BUILD)))

    def test_health_pins_running_build_while_page_identifies_current_files(self):
        h = object.__new__(viewer.ViewerHandler)
        h._send_bytes = Mock()
        h._send_json = Mock()
        with patch.object(viewer, "fingerprint", return_value="b" * 20) as disk:
            h._route_api_get("/api/health")
            disk.assert_not_called()
            info = h._send_json.call_args.args[0]
            self.assertEqual(info["version"], server.SERVER_INFO["version"])
            self.assertRegex(info["build_id"], r"^[a-f0-9]{20}$")
            self.assertTrue(identity.matches(info))
            self.assertTrue(identity.matches(server.SERVER_INFO))
            h._serve_static("/")
            self.assertIn(b'content="bbbbbbbbbbbbbbbbbbbb" data-protocol="1"',
                          h._send_bytes.call_args.args[0])

    def test_unconfirmed_viewer_never_receives_a_project(self):
        healthy = dict(ok=True, viewer=True, version=identity.VERSION, **identity.BUILD)
        for change in (dict(build_id="other"), dict(build_id=None), dict(build_protocol=2),
                       dict(build_protocol=True), dict(version="old"), dict(viewer=False), None):
            with self.subTest(change=change), patch.object(server.urllib.request, "urlopen") as http, \
                    patch.object(server.subprocess, "Popen") as popen, \
                    patch.dict(server._VIEWER_PORT, value=0):
                resp = http.return_value.__enter__.return_value
                resp.status = 200
                resp.read.return_value = json.dumps(healthy | change).encode() if change else b"{}"
                with self.assertRaisesRegex(server.ToolError, "未推送文档"):
                    server.tool_figure_open_viewer({"doc": {"title": "sample"}})
                popen.assert_not_called()
                self.assertEqual(http.call_count, 1)
                self.assertTrue(http.call_args.args[0].endswith("/api/health"))

    def test_matched_viewer_rechecks_at_save_after_a_restart(self):
        with patch.object(server.urllib.request, "urlopen") as http, \
                patch.dict(server._VIEWER_PORT, value=0):
            resp = http.return_value.__enter__.return_value
            resp.status = 200
            resp.read.return_value = json.dumps(
                dict(ok=True, viewer=True, version=identity.VERSION, **identity.BUILD)).encode()
            opened = server.tool_figure_open_viewer({"doc": {"title": "sample"}})
            self.assertTrue(identity.matches(opened))
            self.assertIn("expect_build=" + identity.BUILD["build_id"], opened["url"])
            self.assertEqual(http.call_count, 2)
            body = json.loads(http.call_args.args[0].data)
        self.assertTrue(identity.matches(body["expected_build"]))
        h = object.__new__(viewer.ViewerHandler)
        h._send_json = Mock()
        with patch.dict(identity.BUILD, build_id="different"), patch.object(viewer, "_save_current") as save:
            for path in ("/api/doc", "/api/current"):
                h._handle_save(body, path)
                reply, status = h._send_json.call_args.args
                self.assertEqual(status, 412)
                self.assertEqual(reply["error_code"], "BUILD_MISMATCH")
            save.assert_not_called()

    def test_viewer_write_timeout_stops_before_a_second_post(self):
        with patch.object(server.urllib.request, "urlopen") as http, \
                patch.dict(server._VIEWER_PORT, value=0):
            response = Mock()
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
            response.status = 200
            response.read.return_value = json.dumps(
                dict(ok=True, viewer=True, version=identity.VERSION, **identity.BUILD)).encode()
            http.side_effect = [response, TimeoutError("lost reply")]
            result = server._run_tool("figure_open_viewer", {"doc": {"title": "sample"}})
            self.assertEqual(http.call_count, 2)
            self.assertEqual(result["error_code"], "VIEWER_WRITE_UNCONFIRMED")
            self.assertEqual(result["next_action"], "verify_viewer")
            self.assertFalse(result["retry_unchanged"])

    def test_result_and_manifest_identify_the_same_runtime(self):
        with tempfile.TemporaryDirectory() as folder:
            result = server.tool_figure_export_bundle(dict(
                doc=server.tool_figure_create({"title": "synthetic"})["doc"],
                output_directory=folder, output_contract=dict(formats=["svg"], build_id="spoofed")))
            self.assertEqual(result["errors"], [])
            self.assertTrue(identity.matches(result))
            for key in ("manifest_path", "result_path"):
                self.assertTrue(identity.matches(json.loads(Path(result[key]).read_bytes())))
