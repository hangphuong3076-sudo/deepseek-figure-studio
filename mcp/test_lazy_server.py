"""Fresh-process checks for MCP startup and the optional readers it defers."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

MCP = Path(__file__).resolve().parent


class LazyServerTests(unittest.TestCase):
    def fresh(self, code, requests=()):
        with tempfile.TemporaryDirectory(prefix="figure-lazy-") as folder:
            env = dict(os.environ, FIGURE_DATA_DIR=folder, PYTHONUTF8="1")
            env.pop("DEEPSEEK_API_KEY", None)
            env.pop("ELECTRON_RUN_AS_NODE", None)
            env.pop("PYTHONOPTIMIZE", None)  # Keep the child-process assertions active.
            process = subprocess.run(
                [sys.executable, "-B", "-c", textwrap.dedent(code)],
                input="".join(json.dumps(request) + "\n" for request in requests),
                cwd=MCP,
                env=env,
                capture_output=True,
                encoding="utf-8",
                timeout=20,
            )
        self.assertEqual(process.returncode, 0, process.stderr)
        return [json.loads(line) for line in process.stdout.splitlines()]

    def test_stdio_initialize_and_list_do_not_load_http_xml_or_excel(self):
        # Check imported modules, not an elapsed-time limit sensitive to CI load.
        replies = self.fresh(
            """
            import sys
            before = set(sys.modules)
            import server
            server.main(["--port", "8791"])
            optional = {"urllib.request", "xml.etree.ElementTree", "spreadsheet", "openpyxl",
                        "docio", "figraster", "argparse", "tempfile", "queue", "shutil",
                        "subprocess", "concurrent.futures"}
            loaded = optional.intersection(set(sys.modules) - before)
            assert not loaded, loaded
            assert server._BRIDGE is None
            """,
            [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2024-11-05"},
                },
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            ],
        )
        self.assertEqual([reply["id"] for reply in replies], [1, 2])
        self.assertEqual(replies[0]["result"]["protocolVersion"], "2024-11-05")
        catalog = json.loads((MCP / "tools.json").read_text(encoding="utf-8"))
        self.assertEqual(replies[1]["result"]["tools"], catalog["tools"])

    def test_cold_draw_reuses_one_renderer_and_reaps_it_on_eof(self):
        replies = self.fresh(
            """
            import os, sys, shutil
            import draw_start
            os.environ.setdefault("FIGURE_NODE", shutil.which("node") or "node")
            children = []
            spawn = draw_start.spawn_bridge
            def track(*args):
                assert "server" not in sys.modules
                children.append(spawn(*args))
                return children[-1]
            draw_start.spawn_bridge = track
            draw_start.main(["--port", "8791"])
            assert len(children) == 1 and children[0].poll() is not None
            assert sys.modules["server"]._get_bridge()._req_seq == 1
            """,
            [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
             {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
              "params": {"name": "figure_create", "arguments": {}}}],
        )
        self.assertEqual([reply["id"] for reply in replies], [1, 2])
        self.assertTrue(json.loads(replies[1]["result"]["content"][0]["text"])["ok"])

    def test_failed_renderer_prefetch_uses_normal_lazy_start(self):
        replies = self.fresh(
            """
            import os, shutil
            import draw_start
            os.environ.setdefault("FIGURE_NODE", shutil.which("node") or "node")
            spawn = draw_start.spawn_bridge
            children = []
            def fail_once(*args):
                if not children:
                    children.append(None)
                    raise OSError("transient")
                children.append(spawn(*args))
                return children[-1]
            draw_start.spawn_bridge = fail_once
            draw_start.main(["--port", "8791"])
            import server
            assert server._BRIDGE._proc is None
            assert len(children) == 2 and children[1].poll() is not None
            """,
            [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
             {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
              "params": {"name": "figure_create", "arguments": {}}}],
        )
        self.assertTrue(json.loads(replies[1]["result"]["content"][0]["text"])["ok"])

    def test_first_canvas_warms_document_validator_but_not_raster_export(self):
        self.fresh(
            """
            import os, sys
            from pathlib import Path
            import server
            root = Path(os.environ['FIGURE_DATA_DIR'])
            assert not {'docio', 'export_bounds'}.intersection(sys.modules)
            blank = server.tool_figure_create({'width_mm':183, 'height_mm':180})['doc']
            assert {'docio', 'export_bounds'}.issubset(sys.modules)
            chart = server.tool_figure_create_chart(dict(
                doc=blank, template_id='tpl-scatter', mapping={'x':'x','y':'y'},
                data={'inline': {'columns':['x','y'], 'rows':[[1,10],[2,15],[3,30]]}}))['doc']
            svg = server.tool_figure_render(dict(doc=chart, format='svg'))['svg']
            assert '<svg' in svg
            assert 'figraster' not in sys.modules
            path = root / 'test.svg'
            result = server.tool_figure_export(dict(doc=chart, format='svg', out_path=str(path)))
            assert result['ok'] and path.read_text(encoding='utf8') == svg
            assert server.DOCIO is sys.modules['docio']
            # Text preflight uses the SVG engine, never the bitmap writer.
            assert 'svg_export' in sys.modules
            assert not {'figraster', 'pair_guides', 'pair_annotations'}.intersection(sys.modules)
            assert server.FIGRASTER is sys.modules['figraster']
            """
        )

    def test_missing_project_and_raster_modules_retain_fallback_behavior(self):
        self.fresh(
            """
            import os, sys
            from pathlib import Path
            import server
            sys.modules['docio'] = sys.modules['figraster'] = None
            root = Path(os.environ['FIGURE_DATA_DIR'])
            doc = server.tool_figure_create({})['doc']
            path = root / 'demo.figureproj.json'
            server._save_project_file(doc, path, {})
            assert server._load_project_file(path)['doc']['canvas'] == doc['canvas']
            assert server.DOCIO is None
            try:
                server.tool_figure_export(dict(doc=doc, format='png', out_path=str(root/'demo.png')))
            except server.ToolError as exc:
                assert 'figraster' in str(exc), exc
            else:
                raise AssertionError('missing renderer accepted')
            assert server.FIGRASTER is None and not (root/'demo.png').exists()
            """
        )

    def test_first_long_svg_measures_glyphs_and_blocks_clipped_publication(self):
        self.fresh(
            """
            import os, sys
            from pathlib import Path
            import server
            root = Path(os.environ['FIGURE_DATA_DIR'])
            doc = server.tool_figure_create({'width_mm':183, 'height_mm':86})['doc']
            doc = server.tool_figure_create_chart(dict(
                doc=doc, template_id='tpl-scatter', mapping={'x':'x','y':'y'},
                data={'inline': {'columns':['x','y'], 'rows':[[1,10],[2,15],[3,30]]}}))['doc']
            chart = next(el for el in doc['elements'] if el['type']=='chart')
            chart['chart']['axes'].update(xLabel='W'*115, yLabel='W'*60)
            def export(fmt):
                path = root / ('long.' + fmt)
                rejected = server._run_tool('figure_export', dict(doc=doc, format=fmt, out_path=str(path)))
                assert rejected['error_code']=='EXPORT_LAYOUT_ISSUE' and not path.exists()
                result = server.tool_figure_export(dict(doc=doc, format=fmt, layout_draft=True, out_path=str(path)))
                assert result['status']=='needs_layout_review'
                assert result['ok'] and path.stat().st_size
                return result['export_bounds']
            check = export('svg')
            assert {i['part'] for i in check['issues']} == {'axis-title-x', 'axis-title-y'}
            assert all(i['measurement']=='pdf_glyphs' for i in check['issues'])
            assert 'pypdfium2' in sys.modules
            assert export('pdf') == check
            assert 'figraster' in sys.modules
            assert export('png') == check
            assert 'PIL.Image' in sys.modules
            """
        )

    def test_cold_pdf_starts_one_kernel_and_preserves_error_order(self):
        self.fresh(
            """
            import os, sys
            from pathlib import Path
            from unittest.mock import patch
            import server, svg_export
            path = Path(os.environ['FIGURE_DATA_DIR']) / 'first.pdf'
            doc = dict(schema_version='1.0', id='loaded', elements=[], anchors=[],
                       meta=dict(created='2026-01-01', updated='2026-01-01'),
                       canvas=dict(width_mm=120, height_mm=90, dpi=96, background='#fff'))
            args = dict(doc=doc, format='pdf', out_path=str(path))
            try:
                server.tool_figure_export(dict(args, panel_id='missing'))
            except server.ToolError:
                pass
            else:
                raise AssertionError('bad scope accepted')
            assert server._BRIDGE is None and svg_export._PDF_ENGINE is None
            bridge = server._get_bridge()
            def fail_load():
                assert bridge._alive() and bridge._req_seq == 0
                raise RuntimeError('conversion unavailable')
            with patch.object(svg_export, '_load_pdf_engine', side_effect=fail_load) as load, \\
                    patch.object(server, '_render_svg', side_effect=server.ToolError('bad chart')):
                try:
                    server.tool_figure_export(args)
                except server.ToolError as exc:
                    assert 'bad chart' in str(exc), exc
                else:
                    raise AssertionError('missing render failure')
                assert load.call_count == 1 and not path.exists()
            proc = bridge._proc
            assert server.tool_figure_export(args)['ok']
            assert bridge._proc is proc and path.read_bytes().startswith(b'%PDF')
            assert 'PIL.Image' not in sys.modules
            """
        )

    def test_first_conversion_overlaps_only_the_kernel_request(self):
        self.fresh(
            """
            import threading
            from unittest.mock import patch
            import server, svg_export
            caller = threading.get_ident()
            entered = threading.Barrier(2, timeout=5)
            finished = threading.Event()
            def render(doc, panel_id):
                assert threading.get_ident() != caller and panel_id == 'a'
                entered.wait()
                finished.set()
                return '<svg/>'
            def load():
                assert threading.get_ident() == caller
                entered.wait()
            with patch.object(server._get_bridge(), 'start_if_idle', side_effect=[True, False]), \\
                    patch.object(svg_export, '_load_pdf_engine', side_effect=load) as converter, \\
                    patch.object(server, '_render_svg', side_effect=render) as renderer:
                assert server._render_for_export({}, 'a', 'pdf') == '<svg/>'
                assert finished.is_set()
                assert not any(t.name.startswith('first-svg') for t in threading.enumerate())
                renderer.side_effect = lambda doc, panel_id: threading.get_ident()
                assert server._render_for_export({}, 'b', 'png') == caller
                assert converter.call_count == 1
            """
        )

    def test_pair_warms_platform_only_on_first_import_even_on_invalid_input(self):
        self.fresh(
            """
            import sys, threading
            from unittest.mock import patch
            import server
            assert "pair_data" not in sys.modules
            attempts = []
            def capture():
                attempts.append(threading.get_ident())
            with patch.object(server, '_warm_pdf_platform', side_effect=capture), \\
                    patch.object(sys, 'platform', 'win32'):
                for _ in range(2):
                    assert not server._run_tool("figure_data_pair", {})["ok"]
                    assert not any(t.name == 'first-pdf-platform' for t in threading.enumerate())
                assert len(attempts) == 1 and attempts[0] != threading.get_ident()
            assert "pypdfium2" not in sys.modules and server._BRIDGE is None
            """
        )

    def test_optional_windows_probe_finishes_before_pdf_and_skips_other_calls(self):
        self.fresh(
            """
            import ctypes.util, platform, sys, threading
            from unittest.mock import patch
            import server, svg_export
            caller = threading.get_ident()
            attempts = []
            def unavailable():
                attempts.append(threading.get_ident())
                raise OSError("platform probe unavailable")
            def load():
                assert threading.get_ident() == caller
                assert not any(t.name == 'first-pdf-platform' for t in threading.enumerate())
            with patch.object(server._get_bridge(), 'start_if_idle', side_effect=[True,True,False,True]), \\
                    patch.object(platform, 'system', side_effect=unavailable), \\
                    patch.object(svg_export, '_load_pdf_engine', side_effect=load) as converter, \\
                    patch.object(server, '_render_svg', return_value='<svg/>'), \\
                    patch.object(sys, 'platform', 'win32'):
                assert 'pypdfium2' not in sys.modules
                assert server._render_for_export({}, None, 'svg') == '<svg/>'
                assert not attempts
                for _ in range(2):
                    assert server._render_for_export({}, None, 'pdf') == '<svg/>'
                assert len(attempts) == 1 and attempts[0] != caller
                with patch.object(sys, 'platform', 'linux'):
                    assert server._render_for_export({}, None, 'png') == '<svg/>'
                assert len(attempts) == 1 and converter.call_count == 2
            """
        )

    def test_stdio_defaults_and_explicit_cli_arguments(self):
        self.fresh(
            """
            import server
            assert server._startup_options([]) == (False, server._VIEWER_PORT_DEFAULT, None)
            assert server._startup_options(['--port', '8791']) == (False, 8791, None)
            assert server._startup_options(['--port=8791']) == (False, 8791, None)
            assert server._startup_options(['--viewer','--port','18795','--key-file','demo']) == (True,18795,'demo')
            """
        )

    def test_txt_import_does_not_load_pair_layout_and_keeps_strict_mode(self):
        self.fresh(
            r"""
            import os, sys
            from pathlib import Path
            import server
            path = Path(os.environ["FIGURE_DATA_DIR"]) / "sample.txt"
            raw = b"# Laser: 633 nm\n1000\t1\t\n1002\t2\n"
            path.write_bytes(b"# Laser: 633 nm\n1000\t1\n1002\t2\n")
            result = server.tool_figure_open_data({"path": str(path)})
            assert result["source_info"]["headers"] == ["# Laser: 633 nm"]
            assert result["stats"]["n_rows"] == 2
            path.write_bytes(raw)
            try:
                server.tool_figure_open_data({"path": str(path)})
            except server.ToolError as exc:
                assert "第 2 行" in str(exc)
            else:
                raise AssertionError("MCP reader silently discarded an empty column")
            path.write_bytes(b"1000 1\n1002 NaN")
            try:
                server.tool_figure_open_data({"path": str(path)})
            except server.ToolError as exc:
                assert str(exc) == "TXT 第 2 行须恰有两个有限数值", exc
            else:
                raise AssertionError("non-finite intensity accepted")
            assert not {"pair_data", "pair_review", "pair_annotations"}.intersection(sys.modules)
            import pair_data, spectrum_text
            assert pair_data.spectrum is spectrum_text.spectrum
            try:
                pair_data.spectrum(raw)
            except ValueError as exc:
                assert str(exc) == "TXT 第 2 行不是双列数值，请用 # 标明采集信息", exc
            else:
                raise AssertionError("strict parser discarded an empty column")
            """
        )

    def test_first_use_preserves_aliases_and_viewer_http_mocks(self):
        self.fresh(
            """
            import server
            from unittest.mock import patch
            with patch.object(server.urllib.request, "urlopen") as http:
                http.return_value.__enter__.return_value.status = 200
                assert server._probe_viewer(0)
                server._push_doc_to_viewer(0, {"elements": []})
                assert http.call_count == 2
            svg = '<svg width="80mm" height="50mm"/>'
            assert server._svg_physical_dimensions(svg) == (80, 50)
            import xml.etree.ElementTree as ET
            assert server.ET is ET
            reader = server.SPREADSHEET
            import spreadsheet
            assert reader is spreadsheet
            """
        )

    def test_plain_xlsx_runs_without_loading_excel_library_and_falls_back_on_demand(self):
        from io import BytesIO
        import base64
        from openpyxl import Workbook

        book = Workbook()
        book.active.append(["x", "y"])
        book.active.append([1, 2])
        files = []
        for _ in range(2):
            stream = BytesIO()
            book.save(stream)
            files.append(base64.b64encode(stream.getvalue()).decode("ascii"))
            book.active.append([2, "=A3+1"])
        book.close()
        self.fresh(
            """
            import sys
            import server
            first = server.tool_figure_open_data({"xlsx_base64": %r})
            assert first["data"]["rows"] == [[1, 2]]
            assert first["source_info"]["parser"] == "ooxml"
            assert "openpyxl" not in sys.modules
            later = server.tool_figure_open_data({"xlsx_base64": %r})
            assert "openpyxl" in sys.modules
            assert later["source_info"]["parser"] == "openpyxl"
            assert later["data"]["rows"] == [[1, 2], [2, None]]
            assert later["source_info"]["formula_cache_missing"] == 1
            """ % tuple(files)
        )

    def test_only_validated_workbooks_start_the_bridge_early(self):
        self.fresh(
            """
            from unittest.mock import patch
            import server
            bridge = server._get_bridge()
            reader = server.SPREADSHEET
            with patch.object(bridge, '_restart', return_value=False) as start:
                try:
                    server.tool_figure_open_data({'xlsx_base64':'not-a-workbook!'})
                except server.ToolError:
                    pass
                start.assert_not_called()
                def parse(**kwargs):
                    start.assert_called_once_with()
                    assert bridge._req_seq == 0
                    raise reader.SpreadsheetError("invalid workbook")
                with patch.object(reader, 'open_spreadsheet', side_effect=parse):
                    try:
                        server.tool_figure_open_data({'xlsx_base64':'AA=='})
                    except reader.SpreadsheetError as exc:
                        assert str(exc) == 'invalid workbook'
                    else:
                        raise AssertionError("missing reader error")
            """
        )

    def test_workbook_preview_starts_one_bridge_and_matches_renderer_digest(self):
        self.fresh(
            """
            import json, subprocess
            import os
            from pathlib import Path
            from unittest.mock import patch
            from openpyxl import Workbook
            import server
            path = Path(os.environ["FIGURE_DATA_DIR"]) / 'sheet.xlsx'
            book = Workbook()
            sheet = book.active
            sheet.append(['列 μ', 'text', 'count'])
            sheet.append([1e-7, '光谱🌡', 42])
            sheet.append([1.21, None, True])
            book.save(path)
            book.close()
            bridge = server._get_bridge()
            reader = server.SPREADSHEET
            original = reader.open_spreadsheet
            def parse(**kwargs):
                assert bridge._alive()
                return original(**kwargs)
            with patch.object(reader, 'open_spreadsheet', side_effect=parse):
                preview = server.tool_figure_open_data(dict(path=str(path)))
                process = bridge._proc
                again = server.tool_figure_open_data(dict(path=str(path)))
                assert process is bridge._proc and preview == again
            expected = subprocess.check_output([server._resolve_node(), '-e',
                "require('./lib/diagram.js'); process.stdout.write(globalThis.FigDiagram.hash(JSON.parse(require('fs').readFileSync(0,'utf8'))))"],
                input=json.dumps(preview["data"]).encode()).decode()
            assert expected == preview['source_info']['value_fingerprint']['sha256']
            assert expected == server._table_value_sha256(preview['data'])
            """
        )

    def test_unavailable_reader_is_a_tool_error_not_a_startup_error(self):
        replies = self.fresh(
            """
            import sys
            sys.modules["spreadsheet"] = None
            import server
            server.main([])
            assert server.SPREADSHEET is None
            """,
            [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize"},
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "figure_open_data", "arguments": {"xlsx_base64": "AA=="}},
                },
                {"jsonrpc": "2.0", "id": 3, "method": "ping"},
            ],
        )
        self.assertIn("serverInfo", replies[0]["result"])
        self.assertTrue(replies[1]["result"]["isError"])
        error = json.loads(replies[1]["result"]["content"][0]["text"])["error"]
        self.assertIn("py/spreadsheet.py 不可用", error)
        self.assertEqual(replies[2]["result"], {})


if __name__ == "__main__":
    unittest.main()
