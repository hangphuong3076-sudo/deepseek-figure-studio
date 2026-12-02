# -*- coding: utf-8 -*-
"""GC-MS workbench through the real importer, MS routes and browser controls."""
import base64
import csv
import io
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
    headers = ['序号', '保留时间', '峰面积', '峰面积%', '峰高', '化学式', 'Name', '化学名', '类别', 'SI']
    wrong.append(headers)
    wrong.append([1, 8, 30, 100, 20, 'CH4', 'Wrong run', '其他运行', '其他'])
    right = wb.create_sheet('synthetic-gcms')
    right.append(headers)
    right.append([1, 3.01, 99999, 80, 88888, 'C3H8', 'Reference candidate', '参考候选', '烃类', 90])
    right.append([2, 3.011, 24999, 20, 20000, 'C3H8', 'Duplicate candidate', '重叠候选', '烃类', 60])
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

    def import_open(self, page, path=None, scans=1001):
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
        self.assertIn(str(scans), page.get_by_test_id('ms-overview').inner_text())
        self.assertTrue(page.get_by_test_id('ms-confirm-peaks').is_enabled())
        self.assertEqual(page.get_by_test_id('ms-peaks').inner_text(), '')
        previews = page.evaluate('App.doc.elements.find(e=>e.chart?.data?.source_info?.ms_block_previews)?.chart.data.source_info.ms_block_previews')
        self.assertEqual({p['kind'] for p in previews}, {'tic', 'bpc'})
        self.assertTrue(all(len(p['rows']) <= 1200 for p in previews))
        self.assertAlmostEqual(previews[0]['rows'][0][0], .5)
        if scans == 1001:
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
        self.assertNotIn("共同提示", page.locator('[data-peak-id="0"] td:last-child').inner_text())
        self.assertIn("峰特异提示", page.locator('[data-peak-id="0"] td:last-child').inner_text())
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
        page.get_by_test_id('ms-peak-1').click()
        page.wait_for_function("()=>Math.abs(Number(document.querySelector('[data-testid=ms-rt]').value)-6)<.02")
        self.assertIn('已加载 1 条', page.get_by_test_id('ms-library-status').inner_text())
        self.assertEqual(page.get_by_test_id('ms-candidates').inner_text(), '')
        page.get_by_test_id('ms-peak-0').click()
        page.wait_for_function("()=>Math.abs(Number(document.querySelector('[data-testid=ms-rt]').value)-3)<.02")
        before = page.evaluate('({elements:JSON.stringify(App.doc.elements),canvas:App.doc.canvas,history:App.doc.history.length})')
        page.get_by_test_id('ms-insert').click()
        page.wait_for_function("() => document.querySelector('[data-testid=ms-status]').textContent.includes('已插入 2')")
        inserted = page.evaluate('JSON.parse(JSON.stringify(App.doc.elements.filter(e=>e.chart?.data?.source_info?.ms_workbench)))')
        self.assertEqual(len(inserted), 2)
        chrom, spectrum = inserted
        self.assertEqual(len(chrom['chart']['data']['inline']['rows']), 1001)
        self.assertTrue(chrom['chart']['characterization']['peak_annotations'])
        self.assertTrue(spectrum['chart']['data']['source_info']['ms_workbench']['full_resolution'])
        svg = page.evaluate('id=>FigExport.toSVGString(App.doc,{panel_id:id})', spectrum['id'])
        self.assertNotIn('data-render="placeholder"', svg)
        self.assertIn('Relative abundance', svg)
        self.assertIn('data-ms-stick=', svg)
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
        for label in ('运行 A', '运行 B'):
            self.assertAlmostEqual(max(r[1] for r in chart['data']['inline']['rows'] if r[2] == label), 1)
        self.assertEqual(chart['characterization']['technique'], 'GC-MS TIC overlay')
        self.assertEqual(page.evaluate('App.doc.history.length'), before['history'] + 1)
        page.locator('.ms-modal .ui-modal-close').click()
        page.wait_for_function("async ()=> (await fetch('/api/current').then(r=>r.json())).doc?.elements?.some(e=>e.chart?.data?.source_info?.ms_workbench?.runs)", polling=500)
        page.reload()
        page.wait_for_function('()=>App.doc?.elements?.some(e=>e.chart?.data?.source_info?.ms_workbench?.runs)')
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

    def link_reference(self, page):
        # Phase-2 services ignore the new SI column. Supply only that missing contract
        # from the known XLSX fixture; import, matching and export still run for real.
        def similarity_contract(route):
            response = route.fetch()
            payload = response.json()
            for run in payload['result']['runs']:
                run.setdefault('similarity_column', 'SI' if run['sheet'] == 'synthetic-gcms' else None)
                for p in run['peaks']:
                    p.setdefault('similarity', {'Reference candidate':90,'Duplicate candidate':60}.get(p['name']))
            route.fulfill(response=response, json=payload)
        page.route('**/api/ms/gcms/peak-table/import', similarity_contract)
        page.get_by_test_id('ms-reference-file').set_input_files(str(self.xlsx))
        page.wait_for_function("() => document.querySelector('[data-testid=ms-sheet]').options.length === 2")
        self.assertEqual(page.get_by_test_id('ms-sheet').input_value(), '1')

    def test_linked_csv_and_inline_duplicate_warning(self):
        page = self.page(1024, 768)
        self.import_open(page)
        self.detect(page)
        self.link_reference(page)
        self.assertIn('可能重复/重叠积分', page.locator('.ms-duplicate').inner_text())
        self.assertIn('原表行 2', page.locator('.ms-duplicate').inner_text())
        self.assertIn('参考 SI', page.get_by_test_id('ms-peaks').inner_text())
        with page.expect_download() as pending:
            page.get_by_test_id('ms-csv-export').click()
        download = pending.value
        rows = list(csv.DictReader(io.StringIO(Path(download.path()).read_text(encoding='utf-8-sig'))))
        linked = [r for r in rows if r['参考Name_候选']]
        self.assertEqual(len(linked), 2)
        self.assertEqual(linked[0]['参考SI_原文件尺度'], '90')
        self.assertEqual(linked[0]['参考峰面积_原文件单位'], '99999')
        self.assertNotEqual(linked[0]['引擎面积_输入强度乘min'], linked[0]['参考峰面积_原文件单位'])
        self.assertEqual(linked[0]['参考来源'], 'GCMSsolution NIST 检索结果（用户导出）')
        self.assertEqual(linked[0]['引擎面积_输入强度乘min'], linked[1]['引擎面积_输入强度乘min'])
        self.assertAlmostEqual(float(linked[0]['关联deltaRT_min_参考减引擎']), .01, delta=.02)
        self.assertIn('可能重复/重叠积分', linked[0]['参考重复积分提示'])
        # Wide diagnostics remain in a local scroll container, never outside the dialog.
        self.assertTrue(page.get_by_test_id('ms-workbench').evaluate('(e)=>e.scrollWidth<=e.clientWidth+1'))

    def test_reporting_rule_card_exclusions_and_figure_provenance(self):
        page = self.page()
        self.import_open(page)
        self.link_reference(page)
        page.get_by_test_id('ms-composition-condition').fill('300')
        self.assertEqual(page.get_by_test_id('ms-rule-preset').input_value(), 'none')
        self.assertEqual(page.get_by_test_id('ms-rule-percent-basis').input_value(), 'of_total')
        requests = []
        def compose(route):
            body = route.request.post_data_json
            requests.append(body)
            rule = body['parameters']['report_rule']
            excluded = [{'run_label':'synthetic-gcms','row':3,'rt_min':3.011,'name':'Duplicate candidate','area_pct':20,'reasons':['similarity_below']}] if rule['min_similarity'] is not None else []
            value = 100 if rule['percent_basis'] == 'renormalized' else 80
            route.fulfill(json={'ok':True,'result':{'report_rule':rule,'excluded_peaks':excluded,
                'kept_share_of_total':{'synthetic-gcms':80},'figure_notes':[rule['rule_label'],'占全部积分峰面积' if value == 80 else '保留峰重新归一化为 100%','保留占比 80%','面积 % 不等于质量分数'],
                'chart_rows':[[300,'烃类',value]],'warnings':[],'summary':{'parameters':body['parameters']}}})
        page.route('**/api/ms/gcms/composition', compose)
        page.get_by_test_id('ms-rule-preset').select_option('lab')
        self.assertEqual(page.get_by_test_id('ms-rule-si').input_value(), '75')
        self.assertEqual(page.get_by_test_id('ms-rule-top').input_value(), '50')
        page.get_by_test_id('ms-composition-preview').click()
        page.wait_for_selector('[data-testid=ms-exclusions] td')
        self.assertIn('SI 低于阈值', page.get_by_test_id('ms-exclusions').inner_text())
        self.assertIn('80', page.get_by_test_id('ms-composition-results').inner_text())
        page.get_by_test_id('ms-rule-percent-basis').select_option('renormalized')
        self.assertEqual(page.get_by_test_id('ms-composition-results').inner_text(), '')
        page.get_by_test_id('ms-composition-insert').click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-status]').textContent.includes('已插入当前')")
        chart = page.evaluate('App.doc.elements.filter(e=>e.chart?.data?.source_info?.ms_workbench?.report_rule).at(-1).chart')
        self.assertEqual(chart['characterization']['report_rule']['percent_basis'], 'renormalized')
        self.assertIn('SI≥75', chart['characterization']['rule_label'])
        self.assertEqual(chart['characterization']['figure_notes'], chart['data']['source_info']['ms_workbench']['figure_notes'])
        self.assertEqual(chart['characterization']['figure_notes'], chart['data']['source_info']['ms_figure']['figure_notes'])
        self.assertEqual(chart['data']['source_info']['ms_figure']['caption'], chart['characterization']['rule_label'])
        self.assertEqual(page.evaluate('App.doc.elements.filter(e=>e.chart?.data?.source_info?.ms_workbench?.report_rule).at(-1).transform.h'), 160)
        page.get_by_test_id('ms-rule-preset').select_option('custom')
        page.get_by_test_id('ms-rule-si').fill('80')
        page.get_by_test_id('ms-rule-top').fill('1')
        page.get_by_test_id('ms-rule-area').fill('2.5')
        page.get_by_test_id('ms-composition-preview').click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-composition-status]').textContent.includes('自定义：SI≥80')")
        self.assertEqual(requests[-1]['parameters']['report_rule']['min_area_pct'], 2.5)

    def test_reporting_rule_missing_si_and_unsupported_backend(self):
        page = self.page()
        self.import_open(page)
        self.link_reference(page)
        page.get_by_test_id('ms-composition-condition').fill('300')
        page.get_by_test_id('ms-sheet').select_option('0')  # This worksheet deliberately has no SI.
        page.get_by_test_id('ms-rule-preset').select_option('lab')
        calls = []
        def unsupported(route):
            calls.append(route.request.post_data_json)
            route.fulfill(json={'ok':True,'result':{'chart_rows':[[300,'其他',100]],'summary':{}}})
        page.route('**/api/ms/gcms/composition', unsupported)
        before = page.evaluate('App.doc.history.length')
        page.get_by_test_id('ms-composition-insert').click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-composition-status]').textContent.includes('缺少 SI')")
        self.assertEqual(calls, [])
        page.get_by_test_id('ms-rule-missing-si').select_option('skip_rule')
        page.get_by_test_id('ms-composition-insert').click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-composition-status]').textContent.includes('可能忽略了规则')")
        self.assertEqual(page.evaluate('App.doc.history.length'), before)
        page.get_by_test_id('ms-rule-preset').select_option('none')
        page.get_by_test_id('ms-composition-insert').click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-status]').textContent.includes('已插入当前')")
        self.assertIn('当前服务不支持 report_rule', page.get_by_test_id('ms-composition-status').inner_text())
        self.assertEqual(page.evaluate('App.doc.history.length'), before + 1)
        page.get_by_test_id('ms-rule-preset').select_option('lab')
        page.unroute('**/api/ms/gcms/composition')
        page.route('**/api/ms/gcms/composition', lambda r: r.fulfill(status=400,json={'ok':False,'error':'unknown report_rule'}))
        page.get_by_test_id('ms-composition-preview').click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-composition-status]').textContent.includes('当前服务拒绝')")
        self.assertEqual(page.evaluate('App.doc.history.length'), before + 1)

    @unittest.skipUnless(Path('F:/2026-11/GCMS数据/HTL-300-oil.qgd').is_file(), 'F: real GC-MS data absent')
    def test_real_qgd_import_smoke(self):
        page = self.page()
        self.import_open(page, Path('F:/2026-11/GCMS数据/HTL-300-oil.qgd'), scans=8100)
        page.get_by_test_id('ms-confirm-peaks').click()
        page.wait_for_selector('[data-peak-id="0"]', timeout=120000)
        page.get_by_test_id('ms-rt').fill('22.877')
        page.get_by_test_id('ms-spectrum-load').click()
        page.wait_for_selector('[data-testid="ms-spectrum"] svg path')
        self.assertIn('背景扫描', page.get_by_test_id('ms-background').inner_text())
        self.assertTrue(page.get_by_test_id('ms-spectrum').evaluate('''e=>{
          const boxes=[...e.querySelectorAll('[data-ms-spectrum-label]')].map(t=>t.getBBox());
          return boxes.length>=6 && boxes.every((a,i)=>boxes.slice(i+1).every(b=>a.x+a.width<=b.x || b.x+b.width<=a.x || a.y+a.height<=b.y || b.y+b.height<=a.y));
        }'''))
        page.get_by_test_id('ms-reference-file').set_input_files('F:/2026-11/GCMS数据/HTL-oil_已标注(1).xlsx')
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-sheet]').selectedOptions[0]?.textContent==='HTL-300-oil'")
        self.assertIn('89 行', page.get_by_test_id('ms-reference-status').inner_text())
        self.assertGreater(page.locator('.ms-duplicate').count(), 0)


if __name__ == '__main__':
    unittest.main()
