"""Chrome import wizard: recover voltammetry data from the actual rendered SVG."""

from collections import Counter
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest

from test_modal_layout import HAS_PLAYWRIGHT, _launch_chromium, _ViewerServer

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "instruments"


@unittest.skipUnless(FIXTURES.is_dir(), "本地 ZIP 未附带仪器原始测试文件")
@unittest.skipUnless(HAS_PLAYWRIGHT, "需要 Playwright 和 Chrome/Chromium")
class VoltammetryUI(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright

        sandbox = tempfile.TemporaryDirectory(prefix="figure-voltammetry-ui-")
        self.addCleanup(sandbox.cleanup)
        server = _ViewerServer(sandbox.name)
        self.addCleanup(server.stop)
        server.wait_ready()
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        browser = _launch_chromium(pw)
        self.addCleanup(browser.close)
        self.page = browser.new_page(viewport={"width": 1280, "height": 880})
        self.errors = []
        self.page.on("pageerror", lambda exc: self.errors.append(str(exc)))
        self.page.set_default_timeout(10000)
        self.page.goto(server.base + "/")

    def assert_curve(self, root, source, *, sampled=False):
        # Calibrate from the actual tick marks, independently of the JS renderer,
        # its axis metadata, and the document's copy of the instrument rows.
        curve = root.locator("polyline[data-chart-part=series]")
        curve.first.wait_for()
        self.assertEqual(curve.count(), 1)
        vertices = curve.evaluate("el => Array.from(el.points, p => [p.x, p.y])")
        expected = []
        for i, (axis, label) in enumerate(zip("xy", ["Potential (V)", "Current (A)"])):
            self.assertEqual(
                root.locator(f"text[data-chart-part=axis-title-{axis}]").text_content(), label
            )
            ticks = root.locator(f"text[data-chart-part=axis-tick-{axis}]").evaluate_all(
                """(nodes, axis) => nodes.map(t => [
                    Number(t.textContent.replace('−','-')),
                    t.previousElementSibling[axis+'1'].baseVal.value
                ])""",
                axis,
            )
            self.assertGreaterEqual(len(ticks), 2)
            (a, u), (b, v) = min(ticks), max(ticks)
            scale = (v - u) / (b - a)
            self.assertGreater(scale if axis == "x" else -scale, 0)
            expected.append([u + (row[i] - a) * scale for row in source])

        # CHI's preview is sampled. It must be a subsequence of the original
        # sweep; the created chart must contain every point, including returns.
        if not sampled:
            self.assertEqual(len(vertices), len(source))
        self.assertGreater(len(vertices), 1)
        rows = iter(zip(*expected))
        for i, (px, py) in enumerate(vertices, 1):
            for x, y in rows:
                # Coordinates and tick marks are each rounded to 0.01 SVG units.
                if abs(x - px) < 0.03 and abs(y - py) < 0.03:
                    break
            else:
                self.fail(f"vertex {i} ({px}, {py}) is not in acquisition order")

    def start_import(self, path, *, overlay=False):
        page = self.page
        with page.expect_file_chooser() as chooser:
            page.locator("#panel-import").get_by_role(
                "button", name="导入数据", exact=True
            ).click()
        chooser.value.set_files(path)
        page.wait_for_selector('.dw-step[data-step="instrument"]:not([hidden])')
        if overlay:
            page.check('input[name="instrument-layout"][value="overlay"]')
        page.click('[data-wizard-action="next"]')
        page.wait_for_selector('.dw-stepbtn-on[data-step-btn="2"]')

    def check_import(
        self, path, x_column, y_column, source, technique, *, overlay=False, quick=False
    ):
        self.start_import(path, overlay=overlay)
        page = self.page
        card = page.locator("[data-wizard-quickcard]").inner_text()
        self.assertIn("横轴：" + x_column, card)
        self.assertIn("纵轴：" + y_column, card)
        self.assertNotIn("直接创建会出现折返", card)
        if overlay or technique == "Cyclic voltammetry":
            self.assertIn("分组：Block", card)
        # No manual template, column, unit or ordering correction.
        if not quick:
            page.click('.dw-steps [data-step-btn="5"]')
        page.wait_for_selector(".dw-preview svg, .dw-preview .dw-err")
        error = page.locator(".dw-preview .dw-err")
        self.assertFalse(error.count(), error.all_text_contents())
        details = page.locator(".dw-modal").text_content()
        self.assertNotIn("按 x 排序", details)
        self.assertIn("采集顺序", details)
        repeats = sum(n > 1 for n in Counter(x for x, _ in source).values())
        if repeats:
            self.assertIn(f"{repeats} 个横轴位置", page.locator(".dw-modal").inner_text())
            self.assertNotIn("折线会上下折返", details)
        preview = page.locator(".dw-preview")
        self.assert_curve(
            preview, source, sampled=preview.locator("[data-wizard-sample]").is_visible()
        )
        page.click("[data-wizard-quick]" if quick else '[data-wizard-action="create"]')
        page.locator(".dw-modal").wait_for(state="detached")
        self.assert_curve(page.locator("#svg-stage"), source)
        chart = page.evaluate("App.doc.elements.find(e => e.type === 'chart').chart")
        self.assertEqual(chart["characterization"]["technique"], technique)
        if overlay or technique == "Cyclic voltammetry":
            self.assertEqual(chart["mapping"]["group"], "Block")
        self.assertEqual(chart["mapping"]["x"], x_column)
        self.assertEqual(chart["mapping"]["y"], y_column)
        self.assertEqual(chart["statistics"]["unit_x"], "V")
        self.assertEqual(chart["statistics"]["unit_y"], "A")
        info = chart["data"]["source_info"]
        self.assertEqual(info["line_order"], "input")
        self.assertEqual(info["scan_mapping"], {"x": x_column, "y": y_column})
        self.assertEqual(info["sha256"], sha256(path.read_bytes()).hexdigest())
        self.assertEqual(chart["presentation"]["plot"]["lineOrder"], "input")
        table = chart["data"]["inline"]
        x, y = (table["columns"].index(name) for name in (x_column, y_column))
        self.assertEqual([(row[x], row[y]) for row in table["rows"]], source)
        self.assertFalse(self.errors)

    def import_nova_current_first(self, *, overlay=False, quick=False):
        path = FIXTURES / "autolab_nova_ascii_theher_lsv.txt"
        header, *lines = path.read_text(encoding="utf-8-sig").splitlines()
        current, potential = header.split("\t")
        source = [(float(v), float(a)) for a, v in (s.split("\t") for s in lines if s.strip())]
        self.assertEqual(len(source), 185)
        self.check_import(
            path, potential, current, source, "Voltammetry", overlay=overlay, quick=quick
        )

    def test_multi_scan_defaults_keep_block_boundaries(self):
        from test_scan_contract import BLOCKS

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "unknown.txt"
            path.write_bytes(BLOCKS.encode())
            self.start_import(path)
        page = self.page
        self.assertIn("分组：Block", page.locator("[data-wizard-quickcard]").inner_text())
        page.click("[data-wizard-quick]")
        page.locator(".dw-modal").wait_for(state="detached")
        page.wait_for_selector("#svg-stage polyline[data-chart-part=series]")
        chart = page.evaluate("App.doc.elements.find(e => e.type === 'chart').chart")
        src = chart["data"]["source_info"]
        self.assertEqual(src["scan_mapping"]["group"], "Block")
        self.assertEqual([b["id"] for b in src["blocks"]], ["scan_1", "scan_2", "scan_3"])
        self.assertEqual(chart["mapping"]["group"], "Block")
        lines = page.locator("#svg-stage polyline[data-chart-part=series]")
        self.assertEqual(lines.evaluate_all("els => els.map(el => el.points.length)"), [2, 2, 2])
        self.assertFalse(self.errors)

    def test_nova_current_first_without_method_title(self):
        self.import_nova_current_first()

    def test_nova_quick_create_uses_reader_mapping(self):
        self.import_nova_current_first(quick=True)

    def test_nova_switch_to_overlay_preserves_voltage_mapping(self):
        self.import_nova_current_first(overlay=True)

    def test_invalid_scan_axis_never_commits_blank_chart_and_can_retry(self):
        page = self.page
        self.start_import(FIXTURES / "autolab_nova_ascii_theher_lsv.txt", overlay=True)
        page.click('.dw-steps [data-step-btn="3"]')
        page.select_option('[data-wizard-slot="x"]', "Block")
        page.click('.dw-steps [data-step-btn="5"]')
        page.wait_for_selector(".dw-preview .dw-err")
        advice = page.locator(".dw-preview .dw-err").inner_text()
        self.assertIn("WE(1).Potential (V)", advice)
        self.assertIn("WE(1).Current (A)", advice)
        self.assertNotIn("预计画出 185 行", page.locator(".dw-modal").inner_text())
        page.click('[data-wizard-action="create"]')
        page.get_by_text("扫描曲线无法绘制", exact=False).first.wait_for()
        self.assertTrue(page.locator(".dw-modal").is_visible())
        self.assertEqual(page.evaluate("App.doc.elements.length"), 0)
        page.click('.dw-steps [data-step-btn="3"]')
        page.select_option('[data-wizard-slot="x"]', "WE(1).Potential (V)")
        page.click('.dw-steps [data-step-btn="5"]')
        page.click('[data-wizard-action="create"]')
        page.locator(".dw-modal").wait_for(state="detached")
        page.wait_for_selector("#svg-stage polyline[data-chart-part=series]")
        self.assertFalse(self.errors)

    def test_nova_decimal_comma_return_sweep_without_method_title(self):
        path = FIXTURES / "autolab_nova_ascii_julschleinitz_cv.txt"
        header, *lines = path.read_bytes().decode("latin-1").splitlines()
        columns = header.split(";")
        rows = [s.replace(",", ".").split(";") for s in lines if s.strip()]
        source = [(float(r[0]), float(r[2])) for r in rows]
        self.assertEqual(len(source), 102)
        self.check_import(path, columns[0], columns[2], source, "Voltammetry", quick=True)

    def test_chi_cyclic_scan_both_directions(self):
        path = FIXTURES / "chi_cv_ecat_mit.txt"
        lines = path.read_text(encoding="utf-8-sig").splitlines()
        start = lines.index("Potential/V, Current/A") + 1
        source = [tuple(map(float, s.split(","))) for s in lines[start:] if s.strip()]
        self.assertEqual(len(source), 4400)
        self.check_import(path, "Potential/V", "Current/A", source, "Cyclic voltammetry")


if __name__ == "__main__":
    unittest.main()
