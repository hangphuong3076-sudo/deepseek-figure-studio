"""BET / EIS 分析接口：/api/fit/bet、/api/fit/eis、MCP figure_analyze_bet / figure_fit_eis，
以及属性面板对话框（Playwright，真实仪器样本建图 → 写回 → 撤销）。"""
import json
import math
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
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "py"))

import server  # noqa: E402
from fitting import eis as EIS  # noqa: E402

N_A = 6.02214076e23
EIS_TRUE = {"R0": 10.0, "R1": 100.0, "CPE1_Q": 1e-5, "CPE1_n": 0.9}


def synthetic_bet(n_m=100.0, C=100.0):
    x = np.concatenate([np.linspace(0.01, 0.3, 15), np.linspace(0.35, 0.9, 8)])
    n = n_m * C * x / ((1 - x) * (1 - x + C * x))
    return x, n, n_m / 22414.0 * N_A * 0.162e-18


def synthetic_eis():
    f = np.logspace(5, -1, 40)
    z = EIS.impedance("R0-p(R1,CPE1)", EIS_TRUE, f)
    return f, z


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._old = os.environ.get("FIGURE_DATA_DIR")
        cls._tmp = tempfile.mkdtemp(prefix="fig-analysis-api-")
        os.environ["FIGURE_DATA_DIR"] = cls._tmp
        import viewer
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), viewer.ViewerHandler)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=5)
        if cls._old is None:
            os.environ.pop("FIGURE_DATA_DIR", None)
        else:
            os.environ["FIGURE_DATA_DIR"] = cls._old
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def post(self, path, body):
        req = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.httpd.server_address[1], path),
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_bet_endpoint_recovers_area_and_bjh(self):
        x, n, s_true = synthetic_bet()
        status, out = self.post("/api/fit/bet", {"p": x.tolist(), "n": n.tolist(),
                                                 "unit": "cm3/g STP", "bjh": {"branch": "adsorption"}})
        self.assertEqual(status, 200, out)
        self.assertAlmostEqual(out["result"]["bet"]["S_BET_m2_g"], s_true, delta=s_true * 0.01)
        self.assertIn("bjh", out["result"])
        status, bad = self.post("/api/fit/bet", {"p": [0.1], "n": [1], "unit": "cm3/g STP", "x": 1})
        self.assertEqual(status, 400)
        self.assertFalse(bad["ok"])

    def test_eis_endpoint_sign_convention_and_recovery(self):
        f, z = synthetic_eis()
        body = {"f": f.tolist(), "z_real": z.real.tolist(), "im": (-z.imag).tolist(),
                "im_convention": "-Z''", "circuit": "R0-p(R1,CPE1)"}
        status, out = self.post("/api/fit/eis", body)
        self.assertEqual(status, 200, out)
        for key, value in EIS_TRUE.items():
            self.assertAlmostEqual(out["result"]["params"][key], value, delta=abs(value) * 0.02)
        # 同一列声明成 Z'' 会把容性弧翻到负半平面——拟合结果必然不同，证明约定确实被使用
        status, flipped = self.post("/api/fit/eis", dict(body, im_convention="Z''"))
        self.assertEqual(status, 200, flipped)
        self.assertGreater(flipped["result"]["chi2"], out["result"]["chi2"] * 100)
        status, missing = self.post("/api/fit/eis", {k: v for k, v in body.items()
                                                     if k != "im_convention"})
        self.assertEqual(status, 400)
        self.assertIn("im_convention", missing["error"])


class ToolTests(unittest.TestCase):
    def _chart_doc(self, columns, rows, technique, x, y):
        base = server.tool_figure_create({"title": "analysis"})["doc"]
        made = server.tool_figure_create_chart({
            "doc": base, "chart_type": "scatter",
            "data": {"inline": {"columns": columns, "rows": rows}},
            "mapping": {"x": x, "y": y}})
        chart = next(item for item in made["doc"]["elements"] if item["type"] == "chart")
        doc = server.tool_figure_apply_edits({"doc": made["doc"], "ops": [{
            "op": "set_chart_properties", "targets": [chart["id"]],
            "properties": {"characterization": {"technique": technique}}}]})["doc"]
        return doc, chart["id"]

    def test_bet_tool_results_only_and_writeback(self):
        x, n, s_true = synthetic_bet()
        columns = ["Relative Pressure (p/p0)", "Quantity Adsorbed (cm³/g STP)"]
        rows = [[float(a), float(b)] for a, b in zip(x, n)]
        out = server.tool_figure_analyze_bet({"data": {"columns": columns, "rows": rows},
                                              "p_column": columns[0], "n_column": columns[1]})
        self.assertNotIn("doc", out)
        self.assertEqual(out["result"]["inputs"]["unit"], "cm3/g STP")
        self.assertAlmostEqual(out["result"]["bet"]["S_BET_m2_g"], s_true, delta=s_true * 0.01)
        with self.assertRaisesRegex(server.ToolError, "unit"):
            server.tool_figure_analyze_bet({"data": {"columns": ["p", "n"], "rows": rows},
                                            "p_column": "p", "n_column": "n"})
        doc, cid = self._chart_doc(columns, rows, "BET", columns[0], columns[1])
        written = server.tool_figure_analyze_bet({"doc": doc, "chart_id": cid, "approved": True,
                                                  "p_column": columns[0], "n_column": columns[1]})
        self.assertGreaterEqual(written["applied"], 1)
        texts = [el["text"] for el in written["doc"]["elements"] if el["type"] == "text"]
        self.assertTrue(any(t.startswith("S_BET = ") and "m² g⁻¹" in t for t in texts), texts)
        chart = next(el for el in written["doc"]["elements"] if el["id"] == cid)
        self.assertEqual(chart["chart"]["data"]["inline"]["rows"], rows)  # 不改数据
        self.assertIn("BET", chart["chart"]["characterization"]["fit_model"])
        with self.assertRaisesRegex(server.ToolError, "仅支持 EIS"):
            server.tool_figure_fit_eis({"doc": doc, "chart_id": cid, "circuit": "R0"})

    def test_eis_tool_convention_guards_and_writeback(self):
        f, z = synthetic_eis()
        columns = ["freq/Hz", "Re(Z)/Ohm", "-Im(Z)/Ohm"]
        rows = [[float(a), float(b.real), float(-b.imag)] for a, b in zip(f, z)]
        data = {"columns": columns, "rows": rows}
        out = server.tool_figure_fit_eis({"data": data, "f_column": columns[0],
                                          "re_column": columns[1], "im_column": columns[2],
                                          "circuit": "R0-p(R1,CPE1)"})
        self.assertEqual(out["result"]["inputs"]["im_convention"], "-Z''")
        self.assertAlmostEqual(out["result"]["params"]["R1"], 100.0, delta=2.0)
        with self.assertRaisesRegex(server.ToolError, "冲突"):
            server.tool_figure_fit_eis({"data": data, "f_column": columns[0],
                                        "re_column": columns[1], "im_column": columns[2],
                                        "im_convention": "Z''", "circuit": "R0-p(R1,CPE1)"})
        plain = {"columns": ["f", "a", "b"], "rows": rows}
        with self.assertRaisesRegex(server.ToolError, "im_convention"):
            server.tool_figure_fit_eis({"data": plain, "f_column": "f", "re_column": "a",
                                        "im_column": "b", "circuit": "R0-p(R1,CPE1)"})
        with self.assertRaisesRegex(server.ToolError, "chart_id"):
            server.tool_figure_fit_eis({"data": data, "f_column": columns[0],
                                        "re_column": columns[1], "im_column": columns[2],
                                        "circuit": "R0-p(R1,CPE1)", "approved": True})
        doc, cid = self._chart_doc(columns, rows, "EIS Nyquist", columns[1], columns[2])
        cols = {"re_column": columns[1], "im_column": columns[2]}  # create_chart 自行推断映射
        preview = server.tool_figure_fit_eis(dict(cols, doc=doc, chart_id=cid,
                                                  circuit="R0-p(R1,CPE1)"))
        self.assertNotIn("doc", preview)
        self.assertEqual(preview["result"]["inputs"]["f_column"], "freq/Hz")
        written = server.tool_figure_fit_eis(dict(cols, doc=doc, chart_id=cid,
                                                  circuit="R0-p(R1,CPE1)", approved=True))
        chart = next(el for el in written["doc"]["elements"] if el["id"] == cid)
        inline = chart["chart"]["data"]["inline"]
        self.assertEqual(inline["columns"][-2:], list(server.EIS_FIT_COLUMNS))
        fit_mi = [row[-1] for row in inline["rows"]]
        self.assertTrue(all(v > 0 for v in fit_mi))  # −Z″ 拟合列为正（容性）
        self.assertAlmostEqual(fit_mi[20], rows[20][2], delta=abs(rows[20][2]) * 0.02)
        curves = chart["chart"]["characterization"]["curves"]
        self.assertEqual(curves[0]["role"], "fit")
        with self.assertRaisesRegex(server.ToolError, "已含 EIS 拟合列"):
            server.tool_figure_fit_eis(dict(cols, doc=written["doc"], chart_id=cid,
                                            circuit="R0-p(R1,CPE1)", approved=True))

    def test_tool_specs_registered(self):
        names = {t["name"] for t in server.tools_spec.TOOLS}
        self.assertTrue({"figure_analyze_bet", "figure_fit_eis"} <= names)
        self.assertTrue({"figure_analyze_bet", "figure_fit_eis"} <= set(server.HANDLERS))
        desc = server.tools_spec.get_tool("figure_open_instrument")["description"]
        try:
            import instruments
        except ModuleNotFoundError as exc:  # reader 依赖可选包（如 renishawWiRE），只在 venv 里有
            self.skipTest("当前解释器缺少仪器 reader 依赖 %s，无法在进程内导入 instruments；"
                          "请用 ..\\.venv\\Scripts\\python.exe 运行" % exc.name)
        for fmt in instruments.registry.READERS:
            self.assertIn(fmt, desc)
        # tools.json 按全部 reader 可用的环境生成；缺可选依赖时描述会少列格式，不能比对
        unavailable = getattr(instruments.registry, "UNAVAILABLE_READERS", {})
        if unavailable:
            self.skipTest("当前解释器缺少部分仪器 reader 的可选依赖（%s），tools.json 比对需用 "
                          "..\\.venv\\Scripts\\python.exe 运行" % "、".join(sorted(unavailable)))
        on_disk = json.loads((HERE / "tools.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk, server.tools_spec.build_tools_json(),
                         "tools.json 过期：运行 python tools_spec.py 重新生成")


try:
    from test_modal_layout import HAS_PLAYWRIGHT, _ViewerServer, _launch_chromium
    import test_wizard_ui as _wizard_ui  # 不把 WizardUITest 暴露在模块作用域，免得被重复收集
except Exception:  # pragma: no cover
    HAS_PLAYWRIGHT = False

FIXTURES = HERE / "fixtures" / "instruments"
BET_FIXTURE = ROOT / "docs" / "optimization" / "instruments" / "fixtures" / "pygaps_Micromeritics_Sample_C.xls"


@unittest.skipUnless(HAS_PLAYWRIGHT, "Python playwright + chromium/Chrome 不可用，跳过")
class AnalysisDialogUITest(unittest.TestCase):
    if HAS_PLAYWRIGHT:
        open_page = _wizard_ui.WizardUITest.open_page
        import_button = _wizard_ui.WizardUITest.import_button
        wait_overlays = _wizard_ui.WizardUITest.wait_overlays
        goto_step = _wizard_ui.WizardUITest.goto_step
        _open_instrument = _wizard_ui.WizardUITest._open_instrument
        _finish_instrument = _wizard_ui.WizardUITest._finish_instrument

    @classmethod
    def setUpClass(cls):
        cls.datadir = tempfile.mkdtemp(prefix="fig-analysis-ui-")
        venv_python = ROOT / ".venv" / "Scripts" / "python.exe"
        cls.server = _ViewerServer(cls.datadir,
                                   python_exe=str(venv_python) if venv_python.is_file() else None)
        try:
            cls.server.wait_ready()
        except Exception:
            cls.server.stop()
            shutil.rmtree(cls.datadir, ignore_errors=True)
            raise

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        shutil.rmtree(cls.datadir, ignore_errors=True)

    def setUp(self):
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        self.browser = _launch_chromium(self._pw)

    def tearDown(self):
        try:
            self.browser.close()
        finally:
            self._pw.stop()

    def _chart_from_fixture(self, path):
        page = self.open_page(1280, 900)
        self._open_instrument(page, path)
        self._finish_instrument(page)
        cid = page.evaluate("""() => {
          const el = App.doc.elements.find(item => item && item.type === 'chart');
          App.select([el.id]); return el.id; }""")
        page.wait_for_selector(".analysis-open", state="visible", timeout=10000)
        page.locator(".analysis-open").click()
        return page, cid

    def _undo(self, page):
        page.locator("#btn-undo").click()
        page.wait_for_timeout(600)

    def test_eis_dialog_fit_writeback_and_undo(self):
        page, cid = self._chart_from_fixture(FIXTURES / "gamry_7245929.DTA")
        page.wait_for_selector('[data-testid="eis-dialog"]', timeout=10000)
        self.assertEqual(page.locator('[data-testid="eis-convention"]').input_value(), "-Z''")
        self.assertEqual(page.locator('[data-param="CPE1_n"]').input_value(), "0.9")
        page.locator('[data-testid="eis-preset"]').select_option("R0-p(R1,CPE1)-W1")
        page.locator(".ui-modal-footer button", has_text="拟合").click()
        page.wait_for_function(
            "document.querySelector('[data-testid=\"eis-stats\"]').textContent.includes('χ²')",
            timeout=60000)
        self.assertIn("path", page.locator('[data-testid="eis-plot"]').inner_html())
        page.locator(".ui-modal-footer button", has_text="写入图表").click()
        self.wait_overlays(page, 0, timeout=20000)
        cols_js = "(id) => App.doc.elements.find(e => e.id === id).chart.data.inline.columns"
        self.assertEqual(page.evaluate(cols_js, cid)[-2:], ["Z′ fit (Ω)", "−Z″ fit (Ω)"])
        self._undo(page)
        self.assertNotIn("Z′ fit (Ω)", page.evaluate(cols_js, cid))
        page.context.close()

    @unittest.skipUnless(BET_FIXTURE.is_file(), "缺少 Micromeritics .xls 样本，跳过 BET UI 测试")
    def test_bet_dialog_writeback_and_undo(self):
        # 向导里的 tpl-bet-isotherm（line_multi）对单块等温线缺 group 映射，无法建图；
        # 这里用真实样本经 /api/instrument/open 得到的表，以已校验的 add_element 建散点图。
        page = self.open_page(1280, 900)
        cid = page.evaluate("""async (b64) => {
          const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
          const r = await fetch('/api/instrument/open?file_name=pygaps_Micromeritics_Sample_C.xls',
            {method: 'POST', headers: {'Content-Type': 'application/octet-stream'}, body: bytes});
          const out = await r.json();
          const t = out.table, id = FigDoc.uid('bet-chart');
          await App.commit([{op: 'add_element', element: {id: id, type: 'chart', name: 'isotherm',
            transform: {x: 10, y: 10, w: 120, h: 90, rotation: 0},
            chart: {chartType: 'scatter', mapping: {x: t.columns[0], y: t.columns[1]},
              data: {inline: {columns: t.columns, rows: t.rows}},
              characterization: {technique: 'BET'}}}}], {label: 'test', source: 'user'});
          App.select([id]); return id; }""", __import__("base64").b64encode(
            BET_FIXTURE.read_bytes()).decode("ascii"))
        page.wait_for_selector(".analysis-open", state="visible", timeout=10000)
        page.locator(".analysis-open").click()
        page.wait_for_selector('[data-testid="bet-dialog"]', timeout=10000)
        page.locator('[data-testid="bet-bjh"]').select_option("desorption")
        page.locator(".ui-modal-footer button", has_text="计算").click()
        page.wait_for_selector('[data-testid="bet-sbet"]', timeout=30000)
        self.assertIn("S_BET = 599", page.locator('[data-testid="bet-sbet"]').inner_text())
        self.assertEqual(page.locator("[data-criterion]").count(), 4)
        self.assertEqual(page.locator('[data-testid="bet-plot"] [data-role="range"]').count(), 1)
        page.locator(".ui-modal-footer button", has_text="写入图表").click()
        self.wait_overlays(page, 0, timeout=20000)
        texts_js = "() => App.doc.elements.filter(e => e.type === 'text').map(e => e.text)"
        self.assertIn("S_BET = 599 m² g⁻¹", page.evaluate(texts_js))
        self._undo(page)
        self.assertNotIn("S_BET = 599 m² g⁻¹", page.evaluate(texts_js))
        page.context.close()


if __name__ == "__main__":
    unittest.main()
