# -*- coding: utf-8 -*-
"""Batch imports use real ANDI/QGD readers and scan caches, then one undoable overlay."""
import base64
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

from test_ms_workbench_ui import make_cdf, ENGINE_PYTHON


class MsBatchBrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_modal_layout import HAS_PLAYWRIGHT, _ViewerServer, _launch_chromium
        if not HAS_PLAYWRIGHT:
            raise unittest.SkipTest('Python Playwright + Chromium/Chrome unavailable')
        from playwright.sync_api import sync_playwright
        cls.temp = tempfile.TemporaryDirectory(prefix='ms-batch-ui-')
        cls.addClassCleanup(cls.temp.cleanup)
        cls.data = Path(cls.temp.name)
        cls.files = []
        from scipy.io import netcdf_file
        for condition, scale in [(320, 2), (260, 1), (300, 3)]:
            path = cls.data / ('sample-%s.cdf' % condition)
            make_cdf(path)
            with netcdf_file(str(path), 'a') as f:
                f.variables['intensity_values'][:] *= scale
                f.variables['total_intensity'][:] *= scale
            cls.files.append(path)
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = _launch_chromium(cls.pw)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        from test_modal_layout import _ViewerServer
        self.server = _ViewerServer(str(self.data / self._testMethodName), python_exe=os.environ.get(
            'FIGURE_TEST_PYTHON', str(ENGINE_PYTHON) if ENGINE_PYTHON.is_file() else sys.executable))
        self.addCleanup(self.server.stop)
        self.server.wait_ready()

    def page(self):
        context = self.browser.new_context(viewport={'width': 1366, 'height': 768})
        self.addCleanup(context.close)
        page = context.new_page()
        page.goto(self.server.base)
        page.wait_for_function('() => window.MSBatch && window.App?.doc && window.FigPresets')
        page.locator('#btn-ms-batch').click()
        return page

    def idle(self, page):
        page.wait_for_function('() => document.querySelector(".ms-batch").getAttribute("aria-busy") === "false"')

    def import_files(self, page, files=None):
        page.get_by_test_id('ms-batch-files').set_input_files([str(p) for p in (files or self.files)])
        self.idle(page)
        self.assertNotIn('导入失败', page.get_by_test_id('ms-batch-status').inner_text())

    def conditions(self, page, values=(320, 260, 300)):
        page.get_by_test_id('ms-batch-unit').fill('°C')
        for i, value in enumerate(values):
            page.get_by_test_id('ms-batch-condition-' + str(i)).fill(str(value))

    def preview(self, page):
        page.get_by_test_id('ms-batch-preview-button').click()
        self.idle(page)
        self.assertIn('预览已就绪', page.get_by_test_id('ms-batch-status').inner_text())
        self.assertTrue(page.get_by_test_id('ms-batch-insert').is_enabled())

    def overlay(self, page):
        return page.evaluate('App.doc.elements.filter(e=>e.chart?.data?.source_info?.ms_batch).slice(-1)[0]')

    def test_multi_import_conditions_order_normalization_full_resolution_and_undo(self):
        import numpy as np
        from scipy.integrate import trapezoid
        from scipy.io import netcdf_file
        page = self.page()
        before = page.evaluate('({id:App.doc.id,elements:App.doc.elements,canvas:App.doc.canvas,history:App.doc.history.length})')
        tabs = len(page.request.get(self.server.base+'/api/tabs').json()['tabs'])
        self.import_files(page)
        self.assertEqual(page.evaluate('App.doc.elements'), before['elements'])
        self.assertEqual(page.evaluate('App.doc.history.length'), before['history'])
        self.assertEqual(len(page.request.get(self.server.base+'/api/tabs').json()['tabs']), tabs)
        self.assertEqual(page.get_by_test_id('ms-batch-condition-0').input_value(), '')
        self.assertEqual(page.get_by_test_id('ms-batch-name-0').input_value(), 'sample-320')
        page.get_by_test_id('ms-batch-preview-button').click()
        self.idle(page)
        self.assertIn('不会从文件名自动推断', page.get_by_test_id('ms-batch-status').inner_text())
        self.conditions(page)
        page.get_by_test_id('ms-batch-name-0').fill('改名样本')
        page.get_by_test_id('ms-batch-sort').click()
        self.idle(page)
        ordered = page.locator('.ms-batch-run input[aria-label="条件数值"]').first.input_value()
        self.assertEqual(ordered, '260')
        # Native drag and keyboard-accessible alternatives both change the visible order.
        page.locator('.ms-batch-run').nth(0).drag_to(page.locator('.ms-batch-run').nth(2))
        self.assertEqual([c.input_value() for c in page.locator('.ms-batch-run input[aria-label="条件数值"]').all()], ['300', '260', '320'])
        page.get_by_test_id('ms-batch-sort').click()
        self.idle(page)
        page.get_by_test_id('ms-batch-up-0').click()
        self.idle(page)
        self.assertEqual(page.locator('.ms-batch-run input[aria-label="条件数值"]').nth(1).input_value(), '320')
        page.get_by_test_id('ms-batch-sort').click()
        self.idle(page)
        raw = {}
        for file in self.files:
            with netcdf_file(str(file), 'r', mmap=False) as f:
                raw[file.name] = (f.variables['scan_acquisition_time'][:].copy()/60,
                                  f.variables['total_intensity'][:].copy())
        for mode in ('none', 'max', 'area'):
            page.get_by_test_id('ms-batch-normalization').select_option(mode)
            self.assertTrue(page.get_by_test_id('ms-batch-insert').is_disabled())
            self.preview(page)
            paths = page.get_by_test_id('ms-batch-preview').locator('polyline[data-ms-offset]')
            self.assertEqual(paths.count(), 3)
            # The preview uses <=800 measured points per trace, never full arrays in the DOM.
            for path in paths.all():
                self.assertLessEqual(len(path.get_attribute('points').split()), 800)
            page.get_by_test_id('ms-batch-insert').click()
            self.idle(page)
            self.assertIn('已插入完整 TIC', page.get_by_test_id('ms-batch-status').inner_text())
            el = self.overlay(page)
            chart = el['chart']
            rows = chart['data']['inline']['rows']
            meta = chart['data']['source_info']['ms_batch']
            self.assertEqual(len(rows), 3003)
            self.assertEqual([r['condition'] for r in meta['runs']], [260, 300, 320])
            self.assertEqual(meta['normalization'], mode)
            for run in meta['runs']:
                x, y = raw[run['source_info']['file_name']]
                divisor = 1 if mode == 'none' else float(y.max()) if mode == 'max' else float(trapezoid(y, x))
                self.assertAlmostEqual(run['normalization_divisor'], divisor)
                measured = [p for p in rows if p[2] == run['display_label']]
                np.testing.assert_allclose([p[0] for p in measured], x)
                np.testing.assert_allclose([p[1] for p in measured], y/divisor)
            svg = page.evaluate('id=>FigExport.toSVGString(App.doc,{panel_id:id})', el['id'])
            self.assertNotIn('data-render="placeholder"', svg)
            self.assertIn('1.2', svg)
            self.assertEqual(page.evaluate('App.doc.history.length'), before['history']+1)
            page.locator('.ms-batch-modal .ui-modal-close').click()
            page.locator('#btn-undo').click()
            self.assertEqual(page.evaluate('App.doc.elements'), before['elements'])
            self.assertEqual(page.evaluate('App.doc.canvas'), before['canvas'])
            if mode != 'area':
                page.locator('#btn-ms-batch').click()
                self.import_files(page)
                self.conditions(page)
                page.get_by_test_id('ms-batch-sort').click()
                self.idle(page)

    def test_optional_workpages_open_run_discovery_and_saved_full_data(self):
        page = self.page()
        self.import_files(page, self.files[:2])
        self.conditions(page, (320, 260))
        original_id = page.evaluate('App.doc.id')
        tabs_before = len(page.request.get(self.server.base+'/api/tabs').json()['tabs'])
        page.get_by_test_id('ms-batch-pages').check()
        page.get_by_test_id('ms-batch-normalization').select_option('max')
        self.preview(page)
        page.get_by_test_id('ms-batch-insert').click()
        self.idle(page)
        self.assertIn('已另建 2 个工作页', page.get_by_test_id('ms-batch-status').inner_text())
        self.assertEqual(page.evaluate('App.doc.id'), original_id)
        self.assertEqual(page.evaluate('App.selection()'), [self.overlay(page)['id']])
        tabs = page.request.get(self.server.base+'/api/tabs').json()['tabs']
        self.assertEqual(len(tabs), max(1, tabs_before)+2)
        # Workpages must contain actual complete data and a usable scan-cache source.
        for tab in tabs:
            if tab['id'] == original_id:
                continue
            doc = page.request.get(self.server.base+'/api/tabs/doc?id='+tab['id']).json()['doc']
            if doc['title'].startswith('sample-'):
                self.assertEqual(len(doc['elements'][0]['chart']['data']['inline']['rows']), 1001)
                self.assertTrue(doc['elements'][0]['chart']['data']['source_info']['ms_store']['sha256'])
                provenance = doc['elements'][0]['chart']['data']['source_info']['ms_batch']
                self.assertEqual(provenance['normalization'], 'none')
                self.assertEqual(provenance['runs'][0]['normalization_divisor'], 1)
        page.locator('.ms-batch-modal .ui-modal-close').click()
        page.locator('#btn-export').click()
        dialog = page.locator('[data-export-dialog]')
        self.assertEqual(dialog.locator('select').first.input_value(), 'panel')
        self.assertIn('GC-MS TIC 多运行叠图', dialog.inner_text())
        page.keyboard.press('Escape')
        page.wait_for_function("async()=> (await fetch('/api/current').then(r=>r.json())).doc?.elements?.some(e=>e.chart?.data?.source_info?.ms_batch)")
        page.reload()
        page.wait_for_function('()=>App.doc?.elements?.some(e=>e.chart?.data?.source_info?.ms_batch)')
        page.locator('#btn-ms-batch').click()
        page.get_by_test_id('ms-batch-load-runs').click()
        self.idle(page)
        self.assertGreaterEqual(page.locator('.ms-batch-run').count(), 2)
        self.assertFalse(page.get_by_test_id('ms-batch-choose-0').is_checked())
        page.get_by_test_id('ms-batch-choose-0').check()
        page.get_by_test_id('ms-batch-choose-1').check()
        self.conditions(page, (320, 260))
        self.preview(page)
        history = page.evaluate('App.doc.history.length')
        page.get_by_test_id('ms-batch-insert').click()
        self.idle(page)
        self.assertEqual(len(self.overlay(page)['chart']['data']['inline']['rows']), 2002)
        self.assertTrue(all('ms_batch' not in r['source_info'] for r in self.overlay(page)['chart']['data']['source_info']['ms_batch']['runs']))
        self.assertEqual(page.evaluate('App.doc.history.length'), history+1)
        page.locator('.ms-batch-modal .ui-modal-close').click()
        page.evaluate('MSBatch.open(App.doc.elements.find(e=>e.chart?.data?.source_info?.ms_batch).chart.data.source_info)')
        self.assertEqual(page.locator('.ms-batch-run').count(), 1)
        self.assertTrue(page.get_by_test_id('ms-batch-choose-0').is_checked())

    def test_failed_file_duplicate_names_zero_signal_and_truncated_data_do_not_commit(self):
        from scipy.io import netcdf_file
        zero = self.data / 'zero.cdf'
        make_cdf(zero)
        with netcdf_file(str(zero), 'a') as f:
            f.variables['intensity_values'][:] = 0
            f.variables['total_intensity'][:] = 0
        page = self.page()
        before = page.evaluate('JSON.stringify(App.doc)')
        page.get_by_test_id('ms-batch-files').set_input_files({'name':'broken.qgd','mimeType':'application/octet-stream','buffer':b'not a qgd'})
        self.idle(page)
        self.assertIn('导入失败', page.get_by_test_id('ms-batch-status').inner_text())
        self.import_files(page, [self.files[0], zero])
        self.conditions(page, (320, 0))
        page.get_by_test_id('ms-batch-name-1').fill('sample-320')
        page.get_by_test_id('ms-batch-preview-button').click()
        self.idle(page)
        self.assertIn('重复', page.get_by_test_id('ms-batch-status').inner_text())
        page.get_by_test_id('ms-batch-name-1').fill('zero')
        for mode in ('max', 'area'):
            page.get_by_test_id('ms-batch-normalization').select_option(mode)
            page.get_by_test_id('ms-batch-preview-button').click()
            self.idle(page)
            self.assertIn('为零', page.get_by_test_id('ms-batch-status').inner_text())
            self.assertTrue(page.get_by_test_id('ms-batch-insert').is_disabled())
        def truncate(route):
            response = route.fetch()
            payload = response.json()
            payload['result']['chart']['decimated'] = True
            route.fulfill(response=response, json=payload)
        page.route('**/api/ms/gcms/chromatogram', truncate)
        page.get_by_test_id('ms-batch-normalization').select_option('none')
        page.get_by_test_id('ms-batch-preview-button').click()
        self.idle(page)
        self.assertIn('完整输出上限', page.get_by_test_id('ms-batch-status').inner_text())
        self.assertEqual(page.evaluate('JSON.stringify(App.doc)'), before)

    def test_real_five_oil_qgd_smoke(self):
        data = Path('F:/2026-11/GCMS数据')
        files = [data / ('HTL-%s-oil.qgd' % t) for t in (340, 260, 320, 280, 300)]
        if not all(p.is_file() for p in files):
            self.skipTest('five real oil QGD files absent')
        page = self.page()
        before = page.evaluate('App.doc.history.length')
        self.import_files(page, files)
        self.conditions(page, (340, 260, 320, 280, 300))
        page.get_by_test_id('ms-batch-sort').click()
        self.idle(page)
        page.get_by_test_id('ms-batch-normalization').select_option('max')
        self.preview(page)
        evidence = os.environ.get('MS_BATCH_EVIDENCE')
        if evidence:
            out = Path(evidence)
            out.mkdir(parents=True, exist_ok=True)
            for width, height in ((1366, 768), (1920, 1080)):
                page.set_viewport_size({'width':width,'height':height})
                page.get_by_test_id('ms-batch-status').scroll_into_view_if_needed()
                page.screenshot(path=str(out / ('batch-preview-%s.png' % width)))
                page.get_by_test_id('ms-batch-normalization').scroll_into_view_if_needed()
                page.screenshot(path=str(out / ('batch-settings-%s.png' % width)))
        page.get_by_test_id('ms-batch-insert').click()
        self.idle(page)
        el = self.overlay(page)
        self.assertEqual(len(el['chart']['data']['inline']['rows']), 40500)
        meta = el['chart']['data']['source_info']['ms_batch']
        self.assertEqual([r['condition'] for r in meta['runs']], [260, 280, 300, 320, 340])
        self.assertTrue(all(r['total_scans'] == 8100 for r in meta['runs']))
        self.assertEqual(page.evaluate('App.doc.history.length'), before+1)
        if evidence:
            png = page.evaluate('''async id=>{
              const blob=await FigExport.toRasterBlob(App.doc,{format:'png',dpi:150,panel_id:id});
              return await new Promise(resolve=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result.split(',')[1]);reader.readAsDataURL(blob);});
            }''', el['id'])
            (out / 'five-oil-overlay.png').write_bytes(base64.b64decode(png))
            (out / 'real-result.json').write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding='utf-8')
        page.locator('.ms-batch-modal .ui-modal-close').click()
        if evidence:
            for width, height in ((1366, 768), (1920, 1080)):
                page.set_viewport_size({'width':width,'height':height})
                page.locator('#zoom-fit').click()
                page.screenshot(path=str(out / ('batch-inserted-%s.png' % width)))


if __name__ == '__main__':
    unittest.main()
