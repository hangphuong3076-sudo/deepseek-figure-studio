"""Bound-pair label review and export recovery in an isolated workstation."""

from pathlib import Path
import sys
import tempfile
import unittest

from test_modal_layout import HAS_PLAYWRIGHT, _launch_chromium, _ViewerServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pair_samples import sample


CHECK = "#btn-pair-annotations"
RESTORE = "[data-pair-restore]"
EXPORT_CHECK = "[data-pair-check]"
WRONG = "ΔTm (K142A − WT) = 6.50 °C"


@unittest.skipUnless(HAS_PLAYWRIGHT, "需要 Playwright 和 Chrome/Chromium")
class PairAnnotationUI(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright

        sandbox = tempfile.TemporaryDirectory(prefix="figure-pair-review-")
        self.addCleanup(sandbox.cleanup)
        inputs = Path(sandbox.name) / "input"
        sample(inputs)
        server = _ViewerServer(sandbox.name)
        self.addCleanup(server.stop)
        server.wait_ready()
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        browser = _launch_chromium(pw)
        self.addCleanup(browser.close)
        page = self.page = browser.new_page(viewport={"width": 960, "height": 600})
        self.errors, self.downloads, self.requests = [], [], []
        page.on("pageerror", lambda exc: self.errors.append(str(exc)))
        page.on("download", lambda item: self.downloads.append(item))
        page.on("request", lambda req: self.requests.append(req.url))
        page.set_default_timeout(9000)
        page.goto(server.base + "/")
        page.wait_for_selector("#task-data-pair")
        self.assertTrue(page.is_hidden(CHECK))
        page.click("#task-data-pair")
        page.select_option("#pair-mode", "kinetics_dsf")
        page.set_input_files("#pair-left", inputs / "kinetics.csv")
        page.set_input_files("#pair-right", inputs / "dsf.csv")
        page.select_option("#pair-reference", "WT")
        page.click("[data-pair-preview]")
        page.click("[data-pair-apply]:enabled")
        page.wait_for_selector(CHECK)
        self.original = self.notes()

    def tearDown(self):
        self.assertFalse(self.errors)

    def notes(self):
        return self.page.evaluate("""() => Object.fromEntries(App.doc.elements
            .filter(el => el.id.startsWith('note-')).map(el => [el.id, el]))""")

    def change(self, note_a=None):
        ops = [{"op": "set_text", "targets": ["note-b"], "text": WRONG}]
        if note_a is not None:
            ops.extend([
                {"op": "set_text", "targets": ["note-a"], "text": note_a},
                {"op": "set_style", "targets": ["note-b"], "style": {"fill": "#95468d"}},
                {"op": "move", "targets": ["note-b"], "dx": 0.5, "dy": 0.5},
            ])
        self.page.evaluate("ops => App.commit(ops)", ops)
        self.assertEqual(self.notes()["note-b"]["text"], WRONG)

    def checks(self):
        return sum(req.endswith("/api/data-pair/annotations") for req in self.requests)

    def test_choices_preserve_style_and_undo_together(self):
        page = self.page
        self.change("Mean ± SD")
        before = self.notes()
        rev = page.evaluate("App.doc.history.length")
        self.assertEqual(self.checks(), 0)
        page.click(CHECK)
        page.wait_for_selector(RESTORE)
        a = page.locator('.pair-issue input[value="note-a"]')
        b = page.locator('.pair-issue input[value="note-b"]')
        self.assertFalse(a.is_checked())
        self.assertTrue(b.is_checked())
        self.assertIn("阻止导出 1 项 · 需复核 1 项", page.inner_text(".pair-message"))
        self.assertIn(WRONG, page.text_content(".pair-issues"))
        self.assertIn(self.original["note-b"]["text"], page.text_content(".pair-issues"))
        b.press("Space")
        self.assertTrue(page.is_disabled(RESTORE))
        a.press("Space")
        b.press("Space")
        self.assertEqual(before, self.notes())
        page.click(RESTORE)
        page.wait_for_selector(".pair-review", state="detached")
        after = self.notes()
        for key in before:
            self.assertEqual(after[key], dict(before[key], text=self.original[key]["text"]))
        self.assertEqual(page.evaluate("App.doc.history.length"), rev + 1)
        page.click("#btn-undo")
        page.wait_for_function("s => FigDoc.get(App.doc, 'note-b').text === s", arg=WRONG)
        self.assertEqual(before, self.notes())
        self.assertEqual(self.checks(), 1)
        page.click(CHECK)
        page.click(RESTORE)
        page.wait_for_selector(".pair-review", state="detached")
        self.assertEqual(self.notes()["note-a"], before["note-a"])
        self.assertEqual(self.notes()["note-b"], after["note-b"])

    def test_queued_edit_invalidates_review_and_retry_is_explicit(self):
        page = self.page
        self.change()
        page.route("**/api/data-pair/annotations", lambda route: route.fulfill(
            status=400, json={"ok": False, "error": "核对服务暂不可用"}
        ), times=1)
        page.click(CHECK)
        page.wait_for_selector(".pair-error")
        self.assertIn("暂不可用", page.inner_text(".pair-error"))
        page.get_by_role("button", name="重新核对").click()
        page.wait_for_selector(RESTORE)
        # Queue an earlier edit in the very same event turn as confirmation.
        page.evaluate("""() => {
            App.commit([{op:'set_text', targets:['note-b'], text:'新编辑'}]);
            document.querySelector('[data-pair-restore]').click();
        }""")
        page.wait_for_selector(".pair-error")
        self.assertIn("失效", page.inner_text(".pair-error"))
        self.assertEqual(self.notes()["note-b"]["text"], "新编辑")
        self.assertEqual(self.checks(), 2)
        page.get_by_role("button", name="重新核对").click()
        page.wait_for_selector(RESTORE)
        self.assertTrue(page.is_disabled(RESTORE))
        self.assertIn("新编辑", page.inner_text(".pair-issues"))
        page.keyboard.press("Escape")
        page.wait_for_selector(".pair-review", state="detached")
        self.assertEqual(self.notes()["note-b"]["text"], "新编辑")
        self.assertEqual(self.checks(), 3)

    def export_dialog(self):
        self.page.click("#btn-export")
        dlg = self.page.locator("[data-export-dialog]")
        dlg.get_by_text("SVG", exact=True).click()
        return dlg

    def test_browser_and_folder_exports_offer_repair_then_download(self):
        page = self.page
        self.change()
        quick = page.evaluate("Exporter.quickExport('svg').then(() => '', e => e.message)")
        self.assertIn("PAIR_ANNOTATION_CONFLICT", quick)
        dlg = self.export_dialog()
        for i in (0, 1):
            dlg.locator("[name=export-save-mode]").nth(i).check()
            dlg.get_by_role("button", name="导出 SVG").click()
            page.wait_for_selector(EXPORT_CHECK)
            self.assertEqual(self.checks(), 0)
            self.assertFalse(self.downloads)
        page.click(EXPORT_CHECK)
        self.assertTrue(dlg.is_hidden())
        page.click(RESTORE)
        page.wait_for_selector(".pair-review", state="detached")
        page.click(CHECK)
        page.get_by_text("核对通过", exact=False).wait_for()
        page.keyboard.press("Escape")
        dlg = self.export_dialog()
        dlg.locator("[name=export-save-mode]").first.check()
        dlg.get_by_role("textbox").fill("corrected.svg")
        with page.expect_download() as download:
            dlg.get_by_role("button", name="导出 SVG").click()
        self.assertEqual(download.value.suggested_filename, "corrected.svg")
        self.assertIn("-6.50 °C", download.value.path().read_text(encoding="utf8"))
        self.assertEqual(self.checks(), 2)

    def test_guide_and_unrelated_failure(self):
        page = self.page
        page.evaluate("""() => App.publishDoc(doc => {
            const changed = structuredClone(doc);
            FigDoc.get(changed, 'plot-b').chart.presentation.pair.legendSuffix.WT = ' 70 °C';
            return changed;
        })""")
        dlg = self.export_dialog()
        page.route("**/api/export", lambda route: route.abort(), times=1)
        dlg.get_by_role("button", name="导出 SVG").click()
        dlg.locator("[role=alert]").wait_for()
        self.assertFalse(page.locator(EXPORT_CHECK).count())
        self.assertFalse(self.downloads)
        dlg.get_by_role("button", name="导出 SVG").click()
        page.click(EXPORT_CHECK)
        page.wait_for_selector(".pair-blocking")
        self.assertIn("plot-b", page.inner_text(".pair-issues"))
        self.assertFalse(page.locator(RESTORE).count())
        self.assertFalse(self.downloads)

    def test_bound_download_options_and_unbound_export(self):
        from PIL import Image

        page = self.page
        page.evaluate("App.select(['plot-b'])")
        dlg = self.export_dialog()
        self.assertEqual(dlg.get_by_role("combobox").input_value(), "panel")
        dlg.get_by_role("button", name="150").click()
        for fmt in ("PNG", "JPEG"):
            dlg.get_by_text(fmt, exact=True).click()
            if fmt == "PNG":
                dlg.get_by_role("checkbox").check()
            else:
                dlg.get_by_role("slider").fill("0.74")
            with page.expect_request("**/api/export") as sent, page.expect_download() as download:
                dlg.get_by_role("button", name="导出 " + fmt).click()
            body = sent.value.post_data_json
            self.assertEqual(body["panel_id"], "plot-b")
            self.assertEqual(body["dpi"], 150)
            self.assertEqual(body["transparent"], fmt == "PNG")
            if fmt == "JPEG":
                self.assertEqual(body["quality"], 0.74)
            with Image.open(download.value.path()) as img:
                self.assertEqual(img.format, fmt)
                self.assertLess(img.width, 800)  # 183 mm whole canvas at 150 DPI is > 1000 px.
                if fmt == "PNG":
                    self.assertEqual(img.getchannel("A").getextrema(), (0, 255))
        page.keyboard.press("Escape")
        page.evaluate("Tabs.newEmptyTab()")
        page.wait_for_selector(CHECK, state="hidden")
        with page.expect_download():
            page.evaluate("Exporter.quickExport('svg')")
        # Unbound documents now go through the same checked download as pairs.
        self.assertEqual(sum(req.endswith("/api/export") for req in self.requests), 3)
        self.assertNotIn("需复核", page.inner_text("#toast-root"))

    def test_overlap_blocks_quick_download_and_save_then_allows_retry(self):
        page = self.page
        page.evaluate("""() => {
            const at = id => App.doc.elements.find(e => e.id === id).transform;
            const dx = at('heading-b').x - at('panel-b').x;
            App.commit([{op:'move', targets:['panel-b'], dx, dy:0}]);
        }""")
        quick = page.evaluate("Exporter.quickExport('svg').then(() => '', e => e.message)")
        self.assertIn("版面核验未通过", quick)
        dlg = self.export_dialog()
        for i, endpoint in enumerate(("export", "export-to-dir")):
            dlg.locator("[name=export-save-mode]").nth(i).check()
            with page.expect_response("**/api/" + endpoint) as reply:
                dlg.get_by_role("button", name="导出 SVG").click()
            self.assertEqual(reply.value.status, 400)
            self.assertEqual(reply.value.json()["error_code"], "EXPORT_LAYOUT_ISSUE")
            self.assertFalse(self.downloads)
        page.keyboard.press("Escape")
        page.click("#btn-undo")
        with page.expect_download():
            page.evaluate("Exporter.quickExport('svg')")
        self.assertEqual(len(self.downloads), 1)

    def test_review_reminder_on_all_success_paths(self):
        page = self.page
        page.evaluate("""() => App.commit([
            {op:'set_text', targets:['note-a'], text:'Mean ± SD'},
            {op:'set_text', targets:['note-b'], text:'ΔTm = -6.50 °C'}
        ])""")
        notice = "有 2 项标注需复核"
        with page.expect_download():
            count = page.evaluate("Exporter.quickExport('svg').then(result => result.review_count)")
        self.assertEqual(count, 2)
        self.assertIn(notice + "，点「核对标注」查看", page.inner_text("#toast-root"))

        dlg = self.export_dialog()
        with page.expect_response("**/api/export") as sent, page.expect_download():
            dlg.get_by_role("button", name="导出 SVG").click()
        self.assertEqual(sent.value.headers.get("x-figure-review-count"), "2")
        dlg.locator(EXPORT_CHECK).wait_for()
        self.assertIn(notice, dlg.inner_text())
        self.assertIn("已下载", dlg.inner_text())

        dlg.locator("[name=export-save-mode]").last.check()
        with page.expect_response("**/api/export-to-dir") as saved:
            dlg.get_by_role("button", name="导出 SVG").click()
        result = saved.value.json()
        self.assertEqual(result["review_count"], 2)
        self.assertTrue(Path(result["path"]).is_file())
        dlg.get_by_text("已保存到本机", exact=False).wait_for()
        self.assertIn(notice, dlg.inner_text())
        self.assertEqual(self.checks(), 0)
        dlg.locator(EXPORT_CHECK).click()
        page.wait_for_selector(RESTORE)
        self.assertEqual(page.locator(".pair-review-needed").count(), 2)
        self.assertTrue(page.is_disabled(RESTORE))
        self.assertEqual(self.checks(), 1)

    def test_missing_binding_still_checks_measurements(self):
        page = self.page
        page.evaluate("""() => App.publishDoc(doc => {
            const changed = structuredClone(doc);
            delete changed.meta.pair_bindings;
            return changed;
        })""")
        with page.expect_response("**/api/export") as sent:
            error = page.evaluate("Exporter.quickExport('svg').then(() => '', e => e.message)")
        self.assertEqual(sent.value.status, 400)
        self.assertIn("PAIR_DATA_CHANGED", error)
        self.assertFalse(self.downloads)


if __name__ == "__main__":
    unittest.main()
