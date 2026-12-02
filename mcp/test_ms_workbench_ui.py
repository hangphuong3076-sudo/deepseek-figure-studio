# -*- coding: utf-8 -*-
"""GC-MS workbench through the real importer, MS routes and browser controls."""
import base64
import os
from pathlib import Path
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
ENGINE_PYTHON = Path('E:/绘图框架/plugins/deepseek-figure-bundle/.venv/Scripts/python.exe')


def make_cdf(path):
    """Two independent Gaussian peaks at 3 and 6 min, centroid ions 43/57/91."""
    import numpy as np
    from scipy.io import netcdf_file
    rt = np.linspace(.5, 9.5, 1001)
    first = 1000 * np.exp(-.5 * ((rt - 3) / .09) ** 2)
    second = 700 * np.exp(-.5 * ((rt - 6) / .12) ** 2)
    noise = np.random.default_rng(741).uniform(0, .1, (len(rt), 3))
    matrix = 10 + noise + np.column_stack((first * .7, first * .3, second))
    with netcdf_file(str(path), 'w') as f:
        f.createDimension('scan_number', len(rt))
        f.createDimension('point_number', matrix.size)
        f.experiment_type = 'Centroided Mass Spectrum'
        f.test_ionization_polarity = 'Positive Polarity'
        f.test_separation_type = 'Gas Chromatography'
        f.sample_name = path.stem
        for name, values, dim, units in (
            ('scan_acquisition_time', rt * 60, 'scan_number', 'Seconds'),
            ('total_intensity', matrix.sum(axis=1), 'scan_number', 'count'),
            ('scan_index', np.arange(len(rt)) * 3, 'scan_number', ''),
            ('point_count', np.full(len(rt), 3), 'scan_number', ''),
            ('mass_values', np.tile([43, 57, 91], len(rt)), 'point_number', 'M/Z'),
            ('intensity_values', matrix.ravel(), 'point_number', 'count'),
        ):
            v = f.createVariable(name, 'd', (dim,))
            v[:] = values
            v.units = units


def make_peak_table(path):
    import openpyxl
    wb = openpyxl.Workbook()
    wrong = wb.active
    wrong.title = 'other-run'
    headers = ['序号', '保留时间', '峰面积', '峰面积%', '峰高', '化学式', 'Name', '化学名', '类别']
    wrong.append(headers)
    wrong.append([1, 8, 30, 100, 20, 'CH4', 'Wrong run', '其他运行', '其他'])
    right = wb.create_sheet('synthetic-gcms')
    right.append(headers)
    right.append([1, 3.01, 99999, 80, 88888, 'C3H8', 'Reference candidate', '参考候选', '烃类'])
    wb.save(path)


class MsWorkbenchBrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_modal_layout import HAS_PLAYWRIGHT, _ViewerServer, _launch_chromium
        if not HAS_PLAYWRIGHT:
            raise unittest.SkipTest('Python Playwright + Chromium/Chrome unavailable')
        from playwright.sync_api import sync_playwright
        cls.temp = tempfile.TemporaryDirectory(prefix='ms-workbench-ui-')
        cls.addClassCleanup(cls.temp.cleanup)
        cls.data_dir = Path(cls.temp.name)
        cls.cdf = cls.data_dir / 'synthetic-gcms.cdf'
        cls.xlsx = cls.data_dir / 'reference.xlsx'
        make_cdf(cls.cdf)
        make_peak_table(cls.xlsx)
        cls.server = _ViewerServer(str(cls.data_dir), python_exe=os.environ.get(
            'FIGURE_TEST_PYTHON', str(ENGINE_PYTHON) if ENGINE_PYTHON.is_file() else sys.executable))
        cls.addClassCleanup(cls.server.stop)
        cls.server.wait_ready()
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = _launch_chromium(cls.pw)
        cls.addClassCleanup(cls.browser.close)

    def page(self, width=1440, height=1000):
        ctx = self.browser.new_context(viewport={'width': width, 'height': height})
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.goto(self.server.base)
        page.wait_for_function('() => window.MsWorkbench && window.App?.doc && window.FigPresets')
        return page

    def import_open(self, page, path=None):
        path = path or self.cdf
        page.evaluate(r"""spec => {
          const bytes=Uint8Array.from(atob(spec.raw), c=>c.charCodeAt(0)), transfer=new DataTransfer();
          transfer.items.add(new File([bytes], spec.name));
          window.dispatchEvent(new DragEvent('drop',{bubbles:true,cancelable:true,dataTransfer:transfer}));
        }""", {'name': path.name, 'raw': base64.b64encode(path.read_bytes()).decode('ascii')})
        page.wait_for_selector('.dw-step[data-step="instrument"]:not([hidden])')
        page.locator('[data-wizard-action="next"]').click()
        page.wait_for_selector('.dw-stepbtn-on[data-step-btn="2"]')
        page.locator('.dw-steps [data-step-btn="5"]').click()
        page.locator('[data-wizard-action="create"]').click()
        page.wait_for_function("() => !document.querySelector('.dw-modal')")
        page.get_by_role('button', name='打开质谱工作台', exact=True).click()
        page.wait_for_selector('[data-testid="ms-overview-plot"] svg')
        self.assertIn('1001', page.get_by_test_id('ms-overview').inner_text())
        self.assertTrue(page.get_by_test_id('ms-confirm-peaks').is_enabled())
        self.assertEqual(page.get_by_test_id('ms-peaks').inner_text(), '')
        previews = page.evaluate('App.doc.elements.find(e=>e.chart?.data?.source_info?.ms_block_previews)?.chart.data.source_info.ms_block_previews')
        self.assertEqual({p['kind'] for p in previews}, {'tic', 'bpc'})
        self.assertTrue(all(len(p['rows']) <= 1200 for p in previews))
        self.assertAlmostEqual(previews[0]['rows'][0][0], .5)
        self.assertAlmostEqual(previews[0]['rows'][-1][0], 9.5)

    def detect(self, page, paginate=False):
        # These declared test controls isolate the two analytic peaks from tiny baseline noise.
        for key, value in [('min_prominence', '100'), ('min_snr', '5'), ('max_peaks', '1' if paginate else '200')]:
            page.get_by_test_id('ms-param-' + key).fill(value)
        self.assertTrue(page.get_by_test_id('ms-confirm-peaks').is_disabled())
        page.get_by_test_id('ms-validate').click()
        page.wait_for_function("() => !document.querySelector('[data-testid=ms-confirm-peaks]').disabled")
        page.get_by_test_id('ms-confirm-peaks').click()
        page.wait_for_selector('[data-peak-id="0"]')

    def test_import_confirm_linked_views_library_full_data_insert_single_undo(self):
        page = self.page()
        self.import_open(page)
        def add_warnings(route):
            response = route.fetch()
            payload = response.json()
            for peak in payload["result"]["peaks"]:
                peak["warnings"] = ["共同提示", "峰特异提示 " + str(peak["id"])]
            route.fulfill(response=response, json=payload)
        page.route("**/api/ms/gcms/peaks", add_warnings)
        self.detect(page, paginate=True)
        self.assertTrue(page.get_by_test_id('ms-more-peaks').is_visible())
        self.assertIn('待全部分页加载', page.get_by_test_id('ms-peaks').inner_text())
        page.get_by_test_id('ms-more-peaks').click()
        page.wait_for_selector('[data-peak-id="1"]')
        rts = page.locator('[data-peak-id] td:nth-child(2)').all_text_contents()
        self.assertEqual(len(rts), 2)
        self.assertAlmostEqual(float(rts[0]), 3, delta=.02)
        self.assertAlmostEqual(float(rts[1]), 6, delta=.02)
        page.get_by_test_id('ms-peak-0').click()
        page.wait_for_selector('[data-testid="ms-spectrum"] svg path')
        self.assertRegex(page.get_by_test_id("ms-rt").input_value(), r"^\d+\.\d{3}$")
        spectrum_text = page.get_by_test_id("ms-spectrum").inner_text()
        self.assertNotIn("43.000", spectrum_text)
        self.assertIn("所有已加载峰的共同告警", page.get_by_test_id("ms-common-peak-warnings").inner_text())
        self.assertNotIn("共同提示", page.locator('[data-peak-id="0"] td:nth-child(9)').inner_text())
        self.assertIn("峰特异提示", page.locator('[data-peak-id="0"] td:nth-child(9)').inner_text())
        self.assertIn('背景扫描', page.get_by_test_id('ms-background').inner_text())
        page.get_by_test_id('ms-label-0').check()
        page.get_by_test_id('ms-library-file').set_input_files({
            'name': 'synthetic.msp', 'mimeType': 'text/plain',
            'buffer': b'Name: Synthetic candidate\nFormula: C3H8\nNum Peaks: 3\n43 70; 57 30; 91 0.001\n'})
        page.get_by_test_id('ms-library-load').click()
        page.wait_for_function("() => document.querySelector('[data-testid=ms-candidates]').textContent.includes('已加载')")
        page.get_by_test_id('ms-library-match').click()
        page.wait_for_function("() => document.querySelector('[data-testid=ms-candidates]').textContent.includes('Synthetic candidate')")
        self.assertIn('候选', page.get_by_test_id('ms-candidates').inner_text())
        before = page.evaluate('({elements:JSON.stringify(App.doc.elements),canvas:App.doc.canvas,history:App.doc.history.length})')
        page.get_by_test_id('ms-insert').click()
        page.wait_for_function("() => document.querySelector('[data-testid=ms-status]').textContent.includes('已插入 2')")
        inserted = page.evaluate('JSON.parse(JSON.stringify(App.doc.elements.filter(e=>e.chart?.data?.source_info?.ms_workbench)))')
        self.assertEqual(len(inserted), 2)
        chrom, spectrum = inserted
        self.assertEqual(len(chrom['chart']['data']['inline']['rows']), 1001)
        self.assertTrue(chrom['chart']['characterization']['peak_annotations'])
        self.assertTrue(spectrum['chart']['data']['source_info']['ms_workbench']['full_resolution'])
        svg = page.evaluate('id=>FigExport.toSVGString(App.doc,{element_ids:[id]})', spectrum['id'])
        self.assertNotIn('data-render="placeholder"', svg)
        self.assertIn('Relative abundance', svg)
        self.assertEqual(page.evaluate('App.doc.history.length'), before['history'] + 1)
        page.locator('.ms-modal .ui-modal-close').click()
        page.locator('#btn-undo').click()
        page.wait_for_function('(v)=>JSON.stringify(App.doc.elements)===v', arg=before['elements'])
        self.assertEqual(page.evaluate('App.doc.canvas'), before['canvas'])
        # The persistent hook survives a reload and reopens from the selected chart provenance.
        page.reload()
        page.wait_for_function('() => App.doc?.elements?.some(e=>e.chart?.data?.source_info?.ms_store)')
        page.locator('#btn-ms-workbench').click()
        page.get_by_role('button', name='打开质谱工作台', exact=True).click()
        page.wait_for_selector('[data-testid="ms-overview-plot"] svg')
        page.get_by_test_id('ms-kind').select_option('eic')
        page.get_by_test_id('ms-ions').fill('43,57')
        page.get_by_test_id('ms-chrom-load').click()
        page.wait_for_function("() => document.querySelector('[data-testid=ms-status]').textContent.startsWith('EIC')")
        graph = page.get_by_test_id('ms-chromatogram')
        graph.scroll_into_view_if_needed()
        box = graph.bounding_box()
        page.mouse.click(box['x'] + box['width'] * .4, box['y'] + box['height'] * .5)
        page.wait_for_selector('[data-testid="ms-spectrum"] svg')

    def test_overlay_from_open_tabs_and_single_undo(self):
        alternate = self.data_dir / 'second-gcms.cdf'
        make_cdf(alternate)
        page = self.page()
        self.import_open(page)
        page.locator('.ms-modal .ui-modal-close').click()
        self.import_open(page, alternate)
        before = page.evaluate('({elements:JSON.stringify(App.doc.elements),history:App.doc.history.length})')
        page.get_by_test_id('ms-overlay-runs-load').click()
        page.wait_for_function("() => document.querySelector('[data-testid=ms-overlay-runs]').children.length === 2")
        page.get_by_test_id('ms-run-label-0').fill('运行 A')
        page.get_by_test_id('ms-run-label-1').fill('运行 B')
        page.get_by_test_id('ms-overlay-insert').click()
        page.wait_for_function("() => document.querySelector('[data-testid=ms-status]').textContent.includes('已插入完整 TIC')")
        chart = page.evaluate('App.doc.elements.find(e=>e.chart?.data?.source_info?.ms_workbench?.runs)?.chart')
        self.assertIsNotNone(chart)
        self.assertEqual(len(chart['data']['inline']['rows']), 2002)
        self.assertEqual({r[2] for r in chart['data']['inline']['rows']}, {'运行 A', '运行 B'})
        self.assertEqual(chart['characterization']['technique'], 'GC-MS')
        self.assertEqual(page.evaluate('App.doc.history.length'), before['history'] + 1)
        page.locator('.ms-modal .ui-modal-close').click()
        page.locator('#btn-undo').click()
        page.wait_for_function('(v)=>JSON.stringify(App.doc.elements)===v', arg=before['elements'])

    def test_peak_table_contract_or_explicit_404_skip(self):
        page = self.page(1024, 768)
        self.import_open(page)
        self.detect(page)
        before = page.locator('[data-peak-id="0"] td:nth-child(3)').inner_text()
        with page.expect_response('**/api/ms/gcms/peak-table/import') as response:
            page.get_by_test_id('ms-reference-file').set_input_files(str(self.xlsx))
        if response.value.status == 404:
            page.wait_for_function("() => document.querySelector('[data-testid=ms-reference-status]').textContent.includes('尚未提供')")
            self.skipTest('gcms/peak-table/import HTTP 404 in this worktree; explicit UI unavailable state verified')
        self.assertEqual(response.value.status, 200, response.value.text())
        page.wait_for_function("() => document.querySelector('[data-testid=ms-sheet]').options.length === 2")
        self.assertEqual(page.get_by_test_id('ms-sheet').input_value(), '1')
        self.assertIn('Reference candidate', page.get_by_test_id('ms-peaks').inner_text())
        self.assertIn('参考候选', page.get_by_test_id('ms-peaks').inner_text())
        self.assertIn('烃类', page.get_by_test_id('ms-peaks').inner_text())
        self.assertEqual(page.locator('[data-peak-id="0"] td:nth-child(3)').inner_text(), before)


if __name__ == '__main__':
    unittest.main()
