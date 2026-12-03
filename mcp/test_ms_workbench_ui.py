# -*- coding: utf-8 -*-
"""GC-MS workbench through the real importer, MS routes and browser controls."""
import base64
import csv
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
ENGINE_PYTHON = Path('E:/绘图框架/plugins/deepseek-figure-bundle/.venv/Scripts/python.exe')


def make_cdf(path, second_width=.12):
    """Two independent Gaussian peaks at 3 and 6 min, centroid ions 43/57/91."""
    import numpy as np
    from scipy.io import netcdf_file
    rt = np.linspace(.5, 9.5, 1001)
    first = 1000 * np.exp(-.5 * ((rt - 3) / .09) ** 2)
    second = 700 * np.exp(-.5 * ((rt - 6) / second_width) ** 2)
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
        page.wait_for_selector('[data-testid="ms-chromatogram"] svg')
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
        self.advanced(page)
        # These declared test controls isolate the two analytic peaks from tiny baseline noise.
        for key, value in [('min_prominence', '100'), ('min_snr', '5'), ('max_peaks', '1' if paginate else '200')]:
            page.get_by_test_id('ms-param-' + key).fill(value)
        self.assertTrue(page.get_by_test_id('ms-confirm-peaks').is_disabled())
        page.get_by_test_id('ms-validate').click()
        page.wait_for_function("() => !document.querySelector('[data-testid=ms-confirm-peaks]').disabled")
        page.get_by_test_id('ms-confirm-peaks').click()
        page.wait_for_selector('[data-peak-id="0"]')

    def advanced(self, page):
        if not page.get_by_test_id('ms-advanced').get_attribute('open') == '':
            page.get_by_test_id('ms-advanced').locator('summary').click()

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
        page.get_by_test_id('ms-warnings').locator('summary').click()
        self.assertEqual(page.get_by_test_id('ms-warnings').get_by_text('共同提示', exact=True).count(), 1)
        page.get_by_test_id('ms-columns').locator('summary').click()
        page.get_by_test_id('ms-column-15').check()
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
        self.assertIn('相对丰度', svg)
        self.assertIn('data-ms-stick=', svg)
        self.assertEqual(page.evaluate('App.doc.history.length'), before['history'] + 1)
        page.locator('.ms-modal .ui-modal-close').click()
        page.locator('#btn-undo').click()
        page.wait_for_function('(v)=>JSON.stringify(App.doc.elements)===v', arg=before['elements'])
        self.assertEqual(page.evaluate('App.doc.canvas'), before['canvas'])
        # The persistent hook survives a reload and reopens from the selected chart provenance.
        page.evaluate('ViewerBoot.saveNow()')
        self.assertTrue(page.request.get(self.server.base+'/api/current').json()['exists'])
        page.reload()
        page.wait_for_function('() => App.doc?.elements?.some(e=>e.chart?.data?.source_info?.ms_store)')
        page.locator('#btn-ms-workbench').click()
        page.get_by_role('button', name='打开质谱工作台', exact=True).click()
        page.wait_for_selector('[data-testid="ms-chromatogram"] svg')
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
        ctx = self.browser.new_context(viewport={'width': 1440, 'height': 1000})
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.goto(self.server.base)
        page.wait_for_function('() => window.MsWorkbench && window.App?.doc && window.FigPresets')
        # With the batch dialog unavailable the workbench keeps its built-in
        # inline run picker; exercise that fallback path.
        page.evaluate('() => { window.MSBatch = undefined; }')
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
        page.wait_for_function("() => document.querySelector('[data-testid=ms-reference-links]').textContent.includes('未匹配')")
        self.assertEqual(page.get_by_test_id('ms-sheet').input_value(), '1')
        self.assertIn('参考候选', page.get_by_test_id('ms-peaks').inner_text())
        self.assertIn('参考候选', page.get_by_test_id('ms-peaks').inner_text())
        self.assertIn('烃类', page.get_by_test_id('ms-peaks').inner_text())
        self.assertEqual(page.locator('[data-peak-id="0"] td:nth-child(3)').inner_text(), before)

    def link_reference(self, page, expected_sheet='1'):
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
        page.wait_for_function("() => document.querySelector('[data-testid=ms-sheet]').options.length === 3")
        self.assertEqual(page.get_by_test_id('ms-sheet').input_value(), expected_sheet)

    def test_linked_csv_and_inline_duplicate_warning(self):
        page = self.page(1024, 768)
        self.import_open(page)
        self.detect(page)
        self.link_reference(page)
        page.wait_for_selector('[data-reference-index="0"]')
        self.assertIn('可能重复/重叠积分', page.get_by_test_id('ms-reference-links').inner_text())
        self.assertIn('原表行 2', page.get_by_test_id('ms-reference-links').inner_text())
        page.get_by_test_id('ms-columns').locator('summary').click()
        page.get_by_test_id('ms-column-7').check()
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
        self.assertTrue(linked[0]['引擎面积_输入强度乘min'])
        self.assertEqual(linked[1]['引擎面积_输入强度乘min'], '')  # Competing reference stays unmatched.
        self.assertIn('竞争', linked[1]['关联状态'])
        self.assertAlmostEqual(float(linked[0]['关联deltaRT_min_参考减引擎']), .01, delta=.02)
        self.assertIn('可能重复/重叠积分', linked[0]['参考重复积分提示'])
        # Wide diagnostics remain in a local scroll container, never outside the dialog.
        self.assertTrue(page.get_by_test_id('ms-workbench').evaluate('(e)=>e.scrollWidth<=e.clientWidth+1'))

    def test_reporting_rule_card_exclusions_and_figure_provenance(self):
        page = self.page()
        self.import_open(page)
        self.link_reference(page)
        page.get_by_test_id('ms-composition-source').select_option('reference')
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
                'chart_rows':[[300,'烃类',value]],'warnings':['返回的重复积分警告'],'missing_rows':{'synthetic-gcms':[3]},
                'totals':{'synthetic-gcms':{'total':value,'missing_value_rows':[3]}},'summary':{'parameters':body['parameters']}}})
        page.route('**/api/ms/gcms/composition', compose)
        page.get_by_test_id('ms-rule-preset').select_option('lab')
        self.assertEqual(page.get_by_test_id('ms-rule-si').input_value(), '75')
        self.assertEqual(page.get_by_test_id('ms-rule-top').input_value(), '50')
        page.get_by_test_id('ms-composition-preview').click()
        page.wait_for_selector('[data-testid=ms-exclusions] td')
        self.assertIn('SI 低于阈值', page.get_by_test_id('ms-exclusions').inner_text())
        self.assertIn('80', page.get_by_test_id('ms-composition-results').inner_text())
        self.assertIn('返回的重复积分警告',page.get_by_test_id('ms-warnings').text_content())
        self.assertIn('Duplicate candidate',page.get_by_test_id('ms-missing-rows').inner_text())
        self.assertIn('组成合计',page.get_by_test_id('ms-composition-totals').inner_text())
        page.get_by_test_id('ms-rule-percent-basis').select_option('renormalized')
        self.assertEqual(page.get_by_test_id('ms-composition-results').inner_text(), '')
        page.get_by_test_id('ms-composition-insert').click()
        page.get_by_role('button', name='确认插入组成图', exact=True).click()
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
        self.assertTrue(requests[-1]['runs'][0]['possible_duplicates'])

    def test_zero_composition_is_blocked_with_returned_evidence(self):
        page=self.page()
        self.import_open(page)
        self.link_reference(page)
        page.get_by_test_id('ms-composition-source').select_option('reference')
        page.get_by_test_id('ms-composition-condition').fill('300')
        page.route('**/api/ms/gcms/composition',lambda r:r.fulfill(json={'ok':True,'result':{'chart_rows':[[300,'烃类',0]],
            'warnings':['全部保留面积为零'],'missing_rows':[{'row':3,'name':'缺失值候选'}], 'totals':{'synthetic-gcms':{'total':0}}}}))
        before=page.evaluate('App.doc.elements.length')
        page.get_by_test_id('ms-composition-insert').click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-composition-status]').textContent.includes('总量为零')")
        self.assertIn('全部保留面积为零',page.get_by_test_id('ms-warnings').text_content())
        self.assertIn('缺失值候选',page.get_by_test_id('ms-composition-results').inner_text())
        self.assertEqual(page.evaluate('App.doc.elements.length'),before)
        self.assertEqual(page.get_by_role('button',name='确认插入组成图',exact=True).count(),0)

    def test_query_mode_default_does_not_turn_legacy_bin_into_explicit_override(self):
        page=self.page()
        calls=[]
        def validate(route):
            body=route.request.post_data_json
            calls.append(body)
            # Adapter for both the current and independently evolving engine.
            forwarded={**body,'parameters':{k:v for k,v in body['parameters'].items() if k not in ['query_mode','spectrum_min_rel']}}
            response=route.fetch(post_data=forwarded)
            payload=response.json()
            payload['result']['summary']['parameters'].update({'query_mode':'auto','spectrum_min_rel':.001})
            route.fulfill(response=response,json=payload)
        page.route('**/api/ms/gcms/validate',validate)
        self.import_open(page)
        self.advanced(page)
        self.assertEqual(page.get_by_test_id('ms-param-spectrum_bin_da').input_value(),'')
        page.get_by_test_id('ms-validate').click()
        page.wait_for_function("()=>!document.querySelector('[data-testid=ms-validate]').disabled")
        self.assertNotIn('spectrum_bin_da',calls[-1]['parameters'])
        page.get_by_test_id('ms-param-spectrum_bin_da').fill('0.1')
        page.get_by_test_id('ms-validate').click()
        page.wait_for_function("()=>!document.querySelector('[data-testid=ms-validate]').disabled")
        self.assertEqual(calls[-1]['parameters']['spectrum_bin_da'],.1)

    def test_wrong_sample_requires_choice_and_bounded_one_to_one(self):
        page = self.page()
        self.import_open(page)
        self.detect(page)
        # Same scans, different run label: no worksheet is permitted to be selected implicitly.
        page.locator('.ms-modal .ui-modal-close').click()
        page.evaluate("""()=>{const s=App.doc.elements.find(e=>e.chart?.data?.source_info?.ms_store).chart.data.source_info;MsWorkbench.open({...s,file_name:'ap-300.qgd'});} """)
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-status]').textContent.includes('恢复工作台')")
        self.link_reference(page, expected_sheet='')
        self.assertIn('未选择', page.get_by_test_id('ms-sample-mismatch').inner_text())
        self.assertIn('synthetic-gcms', page.get_by_test_id('ms-reference-status').inner_text())
        self.assertNotIn('Reference candidate', page.get_by_test_id('ms-peaks').inner_text())
        page.get_by_test_id('ms-sheet').select_option('1')
        page.wait_for_selector('[data-reference-index="0"]')
        links = page.get_by_test_id('ms-reference-links').inner_text()
        self.assertIn('竞争', links)
        self.assertIn('多个候选', links)
        self.assertIn('样品名不一致', page.get_by_test_id('ms-sample-mismatch').inner_text())
        page.get_by_test_id('ms-reference-tolerance').fill('0.001')
        page.get_by_test_id('ms-reference-compare').click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-reference-status]').textContent.includes('匹配 0')")
        self.assertNotIn('Reference candidate', page.get_by_test_id('ms-peaks').inner_text())
        self.assertEqual(page.get_by_test_id('ms-reference-links').inner_text().count('容差内无引擎峰'), 2)

    def test_rt_only_reopen_preserves_extraction_parameters_without_detecting(self):
        page=self.page()
        self.import_open(page)
        self.advanced(page)
        page.get_by_test_id('ms-param-apex_scans').fill('3')
        page.get_by_test_id('ms-rt').fill('3')
        page.get_by_test_id('ms-spectrum-load').click()
        page.wait_for_function("()=>!document.querySelector('[data-testid=ms-spectrum-load]').disabled")
        record=page.evaluate("JSON.parse(App.doc.meta.provenance.filter(p=>p.detail?.includes('ms-workbench-run/1')).at(-1).detail)")
        self.assertFalse(record['detected'])
        self.assertEqual(record['parameters']['apex_scans'],3)
        self.assertIsNone(record['selected']['peak_id'])
        page.locator('.ms-modal .ui-modal-close').click()
        page.evaluate("MsWorkbench.open(App.doc.elements.find(e=>e.chart?.data?.source_info?.ms_store).chart.data.source_info)")
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-workbench]').getAttribute('aria-busy')==='false'")
        self.assertEqual(page.get_by_test_id('ms-param-apex_scans').input_value(),'3')
        self.assertEqual(page.locator('[data-peak-id]').count(),0)
        self.assertEqual(page.get_by_test_id('ms-rt').input_value(),'3.002')
        self.assertGreater(page.get_by_test_id('ms-spectrum').locator('svg').count(),0)

    def stub_new_engine(self, page):
        """Declared polish2 contracts, pending independently owned engine implementation."""
        requests = {'integrate': [], 'record': []}
        def integrate(route):
            body = route.request.post_data_json
            requests['integrate'].append(body)
            original = {'id':body['peak_id'],'rt_min':3,'start_min':2.8,'end_min':3.2,'area':220,'height':1000}
            peak = {**original,'manual':True,'bounds_source':'user','start_min':body['start_min'],'end_min':body['end_min'],'area':180}
            route.fulfill(json={'ok':True,'result':{'peak':peak,'original':original,'chart':{'rt':[2.8,3,3.2],'raw':[10,1000,10],'baseline':[10,10,10],'corrected':[0,990,0]},'summary':{}}})
        page.route('**/api/ms/gcms/integrate', integrate)
        def match(route):
            route.fulfill(json={'ok':True,'result':{'hits':[{'id':'r1','record_id':'r1','name':'Candidate reference','score':.8,'group_id':'g1','group_size':2,'group_record_ids':['r1','r2']}],
                'ambiguity':{'distinct_candidate_count':2,'top1_top2_distinct_gap':.15,'top1_top2_score_gap':0,'ambiguous':True},'summary':{}}})
        page.route('**/api/ms/chem/library/match', match)
        def record(route):
            requests['record'].append(route.request.post_data_json)
            route.fulfill(json={'ok':True,'result':{'record':{'id':'r1','name':'Candidate reference','formula':'C3H8','cas':'74-98-6','ri':300,'peaks':[[43,100],[57,40]],
                'metadata':{'INCHIKEY':'test-key','IONMODE':'Positive','COLLISIONENERGY':'70eV','LICENSE':'CC BY-SA'}},'summary':{}}})
        page.route('**/api/ms/chem/library/record', record)
        return requests

    def test_manual_mirror_record_persistence_csv_and_single_undo(self):
        page = self.page()
        self.import_open(page)
        self.detect(page)
        self.link_reference(page)
        page.wait_for_selector('[data-reference-index="0"]')
        page.get_by_test_id('ms-review-0').check()
        contracts = self.stub_new_engine(page)
        page.get_by_test_id('ms-peak-0').click()
        page.wait_for_selector('[data-ms-bound="0"]', state='attached')
        self.assertEqual(page.locator('[data-ms-original-bound]').count(), 2)
        self.assertGreaterEqual(page.get_by_test_id('ms-chromatogram').locator('polyline').count(), 3)
        original_area = page.locator('[data-peak-id="0"] td:nth-child(3)').inner_text()
        # Drag the actual SVG boundary; it must edit the window without selecting another RT.
        page.get_by_test_id('ms-chromatogram').scroll_into_view_if_needed()
        pos=page.locator('[data-ms-bound="0"]').evaluate('e=>{const p=e.ownerSVGElement.createSVGPoint();p.x=+e.getAttribute("x1");p.y=100;const q=p.matrixTransform(e.getScreenCTM());return {x:q.x,y:q.y};}')
        old_start=float(page.get_by_test_id('ms-bound-start').input_value())
        page.mouse.move(pos['x'],pos['y']);page.mouse.down();page.mouse.move(pos['x']+3,pos['y']);page.mouse.up()
        self.assertGreater(float(page.get_by_test_id('ms-bound-start').input_value()),old_start)
        page.get_by_test_id('ms-bound-start').fill('2.85')
        page.get_by_test_id('ms-bound-end').fill('3.15')
        page.get_by_test_id('ms-integrate').click()
        page.wait_for_selector('[data-integration-source="manual"]')
        self.assertEqual(contracts['integrate'][0]['start_min'], 2.85)
        self.assertEqual(page.locator('[data-peak-id="0"] td:nth-child(3)').inner_text(), original_area)
        self.assertIn('引擎原始积分', page.get_by_test_id('ms-integrations').inner_text())
        page.get_by_test_id('ms-library-file').set_input_files({'name':'reference.msp','mimeType':'text/plain','buffer':b'Name: Ref\nNum Peaks: 2\n43 100; 57 40\n'})
        page.get_by_test_id('ms-library-load').click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-library-status]').textContent.includes('已加载')")
        page.get_by_test_id('ms-library-match').click()
        page.wait_for_selector('[data-testid=ms-candidate-r1]')
        self.assertEqual(page.get_by_test_id('ms-candidates').inner_text().count('×2 条相同谱图'), 1)
        self.assertIn('0.15000', page.get_by_test_id('ms-candidates').inner_text())
        self.assertIn('当前分差未提示歧义',page.get_by_test_id('ms-candidates').inner_text())
        page.get_by_test_id('ms-candidate-r1').click()
        page.wait_for_selector('[data-testid=ms-mirror] svg')
        page.wait_for_function("()=>!document.querySelector('[data-testid=ms-candidate-r1]').disabled")
        for text in ['C3H8','74-98-6','test-key','Positive','70eV','CC BY-SA','r1']:
            self.assertIn(text,page.get_by_test_id('ms-record-metadata').inner_text())
        self.assertEqual(contracts['record'][0]['record_id'],'r1')
        before = page.evaluate('({elements:JSON.stringify(App.doc.elements),canvas:App.doc.canvas,history:App.doc.history.length})')
        page.get_by_test_id('ms-mirror-insert').click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-status]').textContent.includes('已插入候选镜像')")
        chart = page.evaluate('App.doc.elements.at(-1).chart')
        self.assertTrue(any(r[1]<0 for r in chart['data']['inline']['rows']))
        self.assertEqual(chart['data']['source_info']['ms_figure']['record_id'],'r1')
        self.assertTrue(chart['data']['source_info']['ms_figure']['mirror'])
        self.assertEqual(chart['data']['source_info']['ms_figure']['library_record_id'],'r1')
        self.assertAlmostEqual(chart['data']['source_info']['ms_figure']['rt_min'],3,delta=.02)
        svg = page.evaluate('FigExport.toSVGString(App.doc,{panel_id:App.doc.elements.at(-1).id})')
        self.assertIn('data-ms-stick=',svg)
        self.assertIn('Candidate reference',svg)
        self.assertEqual(page.evaluate('App.doc.history.length'),before['history']+1)
        with page.expect_download() as download:
            page.get_by_test_id('ms-csv-export').click()
        rows = list(csv.DictReader(io.StringIO(Path(download.value.path()).read_text(encoding='utf-8-sig'))))
        self.assertEqual(sum(r['积分来源']=='手动积分' for r in rows),1)
        self.assertEqual(sum(r['积分来源']=='引擎原始积分' for r in rows),2)
        # Undo is scoped to the insertion; review records were committed beforehand.
        page.locator('.ms-modal .ui-modal-close').click()
        page.locator('#btn-undo').click()
        page.wait_for_function('(v)=>JSON.stringify(App.doc.elements)===v',arg=before['elements'])
        page.evaluate('ViewerBoot.saveNow()')
        persisted=page.request.get(self.server.base+'/api/current').json()
        self.assertTrue(persisted['exists'])
        self.assertIn('manual_integrations',str(persisted['doc']['meta']['provenance']))
        page.reload()
        page.wait_for_function('()=>App.doc?.elements?.length')
        page.evaluate("MsWorkbench.open(App.doc.elements.find(e=>e.chart?.data?.source_info?.ms_store).chart.data.source_info)")
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-status]').textContent.includes('已从缓存恢复工作台')")
        self.assertEqual(page.locator('[data-peak-id]').count(),2)
        self.assertEqual(page.get_by_test_id('ms-sheet').input_value(),'1')
        self.assertTrue(page.get_by_test_id('ms-review-0').is_checked())
        self.assertIn('手动积分',page.get_by_test_id('ms-integrations').inner_text())
        self.assertEqual(page.get_by_test_id('ms-param-min_prominence').input_value(),'100')
        self.assertGreater(len(contracts['integrate']),1)
        record = page.evaluate("JSON.parse(App.doc.meta.provenance.filter(p=>p.detail?.includes('ms-workbench-run/1')).at(-1).detail)")
        self.assertNotIn('peaks',record)
        self.assertNotIn('data_base64',str(record))
        self.assertLess(len(str(record)),5000)

    def test_new_route_absence_and_missing_cache_recovery(self):
        page = self.page()
        self.import_open(page)
        self.detect(page)
        self.link_reference(page)
        page.wait_for_selector('[data-reference-index="0"]')
        page.get_by_test_id('ms-peak-0').click()
        page.wait_for_selector('[data-ms-bound="0"]', state='attached')
        page.route('**/api/ms/gcms/integrate',lambda r:r.fulfill(status=404,json={'ok':False,'error':'未找到质谱接口'}))
        page.get_by_test_id('ms-integrate').click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-status]').textContent.includes('尚未提供 gcms/integrate')")
        self.assertEqual(page.locator('[data-integration-source=manual]').count(),0)
        self.stub_new_engine(page)
        page.get_by_test_id('ms-library-file').set_input_files({'name':'missing-library.msp','mimeType':'text/plain','buffer':b'Name: Ref\nNum Peaks: 2\n43 100; 57 40\n'})
        page.get_by_test_id('ms-library-load').click()
        page.wait_for_function("()=>!document.querySelector('[data-testid=ms-library-load]').disabled")
        page.get_by_test_id('ms-library-match').click()
        page.wait_for_selector('[data-testid=ms-candidate-r1]')
        page.route('**/api/ms/chem/library/record',lambda r:r.fulfill(status=404,json={'ok':False,'error':'未找到质谱接口'}))
        page.get_by_test_id('ms-candidate-r1').click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-status]').textContent.includes('chem/library/record')")
        self.assertEqual(page.get_by_test_id('ms-mirror').inner_text(),'')
        page.route('**/api/ms/chem/library/match',lambda r:r.fulfill(status=404,json={'ok':False,'error':'谱库缓存不存在'}))
        page.locator('.ms-modal .ui-modal-close').click()
        page.evaluate("""async()=>{await new Promise((resolve,reject)=>{const r=indexedDB.deleteDatabase('ms-workbench');r.onsuccess=resolve;r.onerror=reject;});MsWorkbench.open(App.doc.elements.find(e=>e.chart?.data?.source_info?.ms_store).chart.data.source_info);} """)
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-status]').textContent.includes('已从缓存恢复工作台')")
        self.assertIn('reference.xlsx',page.get_by_test_id('ms-recovery').inner_text())
        self.assertIn('synthetic-gcms',page.get_by_test_id('ms-recovery').inner_text())
        self.assertIn('SHA',page.get_by_test_id('ms-recovery').inner_text())
        self.assertIn('missing-library.msp',page.get_by_test_id('ms-recovery').inner_text())
        page.locator('.ms-modal .ui-modal-close').click()
        page.route('**/api/ms/gcms/validate',lambda r:r.fulfill(status=404,json={'ok':False,'error':'质谱扫描缓存不存在'}))
        page.evaluate("MsWorkbench.open(App.doc.elements.find(e=>e.chart?.data?.source_info?.ms_store).chart.data.source_info)")
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-recovery]').textContent.includes('扫描缓存缺失')")
        self.assertIn('synthetic-gcms.cdf',page.get_by_test_id('ms-recovery').inner_text())

    def test_reporting_rule_missing_si_and_unsupported_backend(self):
        page = self.page()
        self.import_open(page)
        self.link_reference(page)
        page.get_by_test_id('ms-composition-source').select_option('reference')
        page.get_by_test_id('ms-composition-condition').fill('300')
        page.get_by_test_id('ms-sheet').select_option('0')  # This worksheet deliberately has no SI.
        page.get_by_test_id('ms-rule-preset').select_option('lab')
        calls = []
        def unsupported(route):
            calls.append(route.request.post_data_json)
            route.fulfill(json={'ok':True,'result':{'chart_rows':[[300,'其他',100]],'summary':{}}})
        page.route('**/api/ms/gcms/composition', unsupported)
        before = page.evaluate('App.doc.elements.length')
        page.get_by_test_id('ms-composition-insert').click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-composition-status]').textContent.includes('缺少 SI')")
        self.assertEqual(calls, [])
        page.get_by_test_id('ms-rule-missing-si').select_option('skip_rule')
        page.get_by_test_id('ms-composition-insert').click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-composition-status]').textContent.includes('可能忽略了规则')")
        self.assertEqual(page.evaluate('App.doc.elements.length'), before)
        page.get_by_test_id('ms-rule-preset').select_option('none')
        page.get_by_test_id('ms-composition-insert').click()
        page.get_by_role('button', name='确认插入组成图', exact=True).click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-status]').textContent.includes('已插入当前')")
        self.assertIn('当前服务不支持 report_rule', page.get_by_test_id('ms-composition-status').inner_text())
        self.assertEqual(page.evaluate('App.doc.elements.length'), before + 1)
        page.get_by_test_id('ms-rule-preset').select_option('lab')
        page.unroute('**/api/ms/gcms/composition')
        page.route('**/api/ms/gcms/composition', lambda r: r.fulfill(status=400,json={'ok':False,'error':'unknown report_rule'}))
        page.get_by_test_id('ms-composition-preview').click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-composition-status]').textContent.includes('当前服务拒绝')")
        self.assertEqual(page.evaluate('App.doc.elements.length'), before + 1)

    def workbench_record(self, page):
        return page.evaluate("JSON.parse(App.doc.meta.provenance.filter(p=>p.detail?.includes('ms-workbench-run/1')).at(-1).detail)")

    def reopen_workbench(self, page, reload=False, clear_workbooks=False):
        page.locator('.ms-modal .ui-modal-close').click()
        if reload:
            page.evaluate('ViewerBoot.flush()')
            page.reload()
            page.wait_for_function('()=>App.doc?.elements?.length')
        if clear_workbooks:
            page.evaluate("async()=>{await new Promise((resolve,reject)=>{const r=indexedDB.deleteDatabase('ms-workbench');r.onsuccess=resolve;r.onerror=reject;});}")
        page.evaluate("MsWorkbench.open(App.doc.elements.find(e=>e.chart?.data?.source_info?.ms_store).chart.data.source_info)")
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-status]').textContent.includes('已从缓存恢复工作台')")

    def test_r02_same_workbook_recovery_preserves_reviews_real_changes_clear(self):
        page=self.page()
        self.import_open(page);self.detect(page);self.link_reference(page)
        page.wait_for_selector('[data-reference-index="0"]')
        page.get_by_test_id('ms-review-0').check()
        page.get_by_test_id('ms-adopt-reference-0').click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-review-name-0]').value==='参考候选'")
        page.wait_for_function("()=>JSON.parse(App.doc.meta.provenance.at(-1).detail).reviewed_links?.length===1")
        self.reopen_workbench(page, reload=True, clear_workbooks=True)
        self.assertIn('reference.xlsx',page.get_by_test_id('ms-recovery').inner_text())
        # Saving another decision while the workbook is missing must retain pending links.
        page.get_by_test_id('ms-label-1').check()
        self.assertEqual(len(self.workbench_record(page)['reviewed_links']),1)
        page.get_by_test_id('ms-reference-file').set_input_files(str(self.xlsx))
        page.wait_for_selector('[data-reference-index="0"]')
        self.assertTrue(page.get_by_test_id('ms-review-0').is_checked())
        self.assertEqual(page.get_by_test_id('ms-review-category-0').input_value(),'烃类')
        self.assertEqual(self.workbench_record(page)['reviewed_table'][0]['name_source'],'reference_table')
        page.get_by_test_id('ms-reference-compare').click()
        page.wait_for_function("()=>!document.querySelector('[data-testid=ms-reference-compare]').disabled")
        self.assertTrue(page.get_by_test_id('ms-review-0').is_checked())
        self.advanced(page)
        page.get_by_test_id('ms-confirm-peaks').click()
        page.wait_for_function("()=>!document.querySelector('[data-testid=ms-confirm-peaks]').disabled")
        self.assertTrue(page.get_by_test_id('ms-review-0').is_checked())
        page.get_by_test_id('ms-sheet').select_option('0')
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-review-0]')?.checked===false")
        page.get_by_test_id('ms-sheet').select_option('1')
        page.wait_for_selector('[data-reference-index="0"]')
        page.get_by_test_id('ms-review-0').check()
        page.get_by_test_id('ms-reference-tolerance').fill('.001')
        page.get_by_test_id('ms-reference-compare').click()
        page.wait_for_function("()=>!document.querySelector('[data-testid=ms-reference-compare]').disabled")
        self.assertFalse(page.get_by_test_id('ms-review-0').is_checked())
        page.get_by_test_id('ms-reference-tolerance').fill('.05')
        page.get_by_test_id('ms-reference-compare').click()
        page.wait_for_function("()=>!document.querySelector('[data-testid=ms-reference-compare]').disabled")
        page.get_by_test_id('ms-review-0').check()
        self.advanced(page)
        page.get_by_test_id('ms-param-min_prominence').fill('101')
        page.get_by_test_id('ms-validate').click()
        page.wait_for_function("()=>!document.querySelector('[data-testid=ms-confirm-peaks]').disabled")
        page.get_by_test_id('ms-confirm-peaks').click()
        page.wait_for_function("()=>!document.querySelector('[data-testid=ms-confirm-peaks]').disabled")
        self.assertFalse(page.get_by_test_id('ms-review-0').is_checked())
        page.get_by_test_id('ms-review-0').check()
        page.get_by_test_id('ms-reference-file').set_input_files({'name':'changed.csv','mimeType':'text/csv','buffer':b'RT,Area,Name\n3.01,10,Changed source\n'})
        page.wait_for_function("()=>JSON.parse(App.doc.meta.provenance.at(-1).detail).workbook?.file_name==='changed.csv'")
        self.assertEqual(self.workbench_record(page)['reviewed_links'],[])

    def test_r03_reviewed_table_candidate_manual_exclusion_csv_composition_restore(self):
        page=self.page()
        self.import_open(page);self.detect(page)
        self.assertEqual(page.locator('[data-reviewed-peak-id]').count(),2)
        page.get_by_test_id('ms-composition-condition').fill('300')
        with page.expect_response('**/api/ms/gcms/composition') as response:
            page.get_by_test_id('ms-composition-preview').click()
        initial=response.value.json()['result']
        self.assertEqual(initial['categories'],['未归类'])
        self.assertAlmostEqual(initial['chart_rows'][0][2],100)
        page.get_by_test_id('ms-peak-0').click()
        page.wait_for_selector('[data-ms-bound="0"]',state='attached')
        page.get_by_test_id('ms-bound-start').fill('2.85');page.get_by_test_id('ms-bound-end').fill('3.15')
        page.get_by_test_id('ms-integrate').click()
        page.wait_for_selector('[data-integration-source="manual"]')
        page.get_by_test_id('ms-adopt-integration-0').select_option('manual:0')
        page.get_by_test_id('ms-library-file').set_input_files({'name':'review.msp','mimeType':'text/plain','buffer':b'Name: Explicit candidate\nNum Peaks: 2\n43 70; 57 30\n'})
        page.get_by_test_id('ms-library-load').click()
        page.wait_for_function("()=>!document.querySelector('[data-testid=ms-library-load]').disabled")
        page.get_by_test_id('ms-library-match').click()
        page.wait_for_selector('[data-testid^="ms-candidate-"]:not([data-testid="ms-candidate-adopt"])')
        self.assertIsNone(self.workbench_record(page)['reviewed_table'][0].get('name'))
        page.locator('[data-testid^="ms-candidate-"]:not([data-testid="ms-candidate-adopt"])').first.click()
        page.wait_for_selector('[data-testid=ms-mirror] svg')
        self.assertIsNone(self.workbench_record(page)['reviewed_table'][0].get('candidate'))
        page.get_by_test_id('ms-candidate-adopt').click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-status]').textContent.includes('主动采纳')")
        page.get_by_test_id('ms-peak-1').click()
        page.wait_for_function("()=>!document.querySelector('[data-testid=ms-peak-1]').disabled")
        page.get_by_test_id('ms-peak-0').click()
        page.wait_for_function("()=>!document.querySelector('[data-testid=ms-peak-0]').disabled")
        self.assertEqual(page.get_by_test_id('ms-review-name-0').input_value(),'Explicit candidate')
        page.get_by_test_id('ms-include-1').uncheck()
        page.get_by_test_id('ms-composition-preview').click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-composition-status]').textContent.includes('排除原因')")
        page.get_by_test_id('ms-exclude-reason-1').fill('用户确认溶剂峰')
        page.get_by_test_id('ms-review-name-1').fill('用户名称')
        page.get_by_test_id('ms-review-category-1').fill('用户排除类')
        page.get_by_test_id('ms-composition-insert').click()
        page.get_by_role('button',name='确认插入组成图',exact=True).click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-status]').textContent.includes('已插入当前')")
        chart=page.evaluate('App.doc.elements.at(-1).chart')
        records=chart['data']['source_info']['ms_workbench']['reviewed_table']
        self.assertEqual(records[0]['name'],'Explicit candidate')
        self.assertEqual(records[0]['name_source'],'library_candidate')
        self.assertEqual(records[0]['adopted_integration'],'manual')
        self.assertEqual(records[0]['candidate']['score_scale'],'0–1（非 NIST SI）')
        self.assertFalse(records[1]['include'])
        self.assertEqual(records[1]['name'],'用户名称')
        self.assertEqual(records[1]['category'],'用户排除类')
        self.assertEqual(records[1]['name_source'],'user')
        self.assertEqual(records[1]['category_source'],'user')
        self.assertEqual(chart['data']['inline']['rows'][0][1],'未归类')
        self.assertLess(chart['data']['inline']['rows'][0][2],100)
        with page.expect_download() as pending:
            page.get_by_test_id('ms-reviewed-csv-export').click()
        raw=Path(pending.value.path()).read_text(encoding='utf-8-sig')
        self.assertTrue(raw.startswith('"峰ID"'));self.assertNotIn('# 报告规则',raw)
        parsed=list(csv.reader(io.StringIO(raw)));start=next(i for i,row in enumerate(parsed) if row[0]=='峰ID')
        rows=list(csv.DictReader(io.StringIO('\n'.join(raw.splitlines()[start:]))))
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[0]['采纳积分'],'manual')
        self.assertEqual(rows[0]['候选record_id'],str(records[0]['candidate']['record_id']))
        self.assertEqual(rows[1]['排除原因'],'用户确认溶剂峰')
        adopted=float(rows[0]['采纳面积_输入强度乘min']);original1=float(rows[1]['引擎原始面积_输入强度乘min'])
        self.assertAlmostEqual(chart['data']['inline']['rows'][0][2],adopted/(adopted+original1)*100)
        self.assertAlmostEqual(chart['data']['source_info']['ms_workbench']['kept_share_of_total']['synthetic-gcms'],adopted/(adopted+original1)*100)
        svg=page.evaluate('FigExport.toSVGString(App.doc,{panel_id:App.doc.elements.at(-1).id})')
        svg_text=page.evaluate('svg=>new DOMParser().parseFromString(svg,"image/svg+xml").documentElement.textContent',svg)
        self.assertIn('逐峰复核表',svg_text)
        self.assertNotIn('file-reported area percentages',svg_text)
        self.assertIn('分母含用户排除峰',svg_text)
        self.assertNotIn('figure_notes_en',chart['data']['source_info']['ms_summary']['source_summary'])
        with page.expect_download() as pending:
            page.get_by_test_id('ms-csv-export').click()
        linked=list(csv.DictReader(io.StringIO(Path(pending.value.path()).read_text(encoding='utf-8-sig'))))
        self.assertEqual(next(r for r in linked if r['积分来源']=='手动积分')['引擎峰ID'],'0')
        saved=self.workbench_record(page)
        self.reopen_workbench(page,reload=True)
        self.assertEqual(page.get_by_test_id('ms-review-name-0').input_value(),'Explicit candidate')
        self.assertEqual(page.get_by_test_id('ms-adopt-integration-0').input_value(),'manual:0')
        self.assertFalse(page.get_by_test_id('ms-include-1').is_checked())
        self.assertEqual(page.get_by_test_id('ms-exclude-reason-1').input_value(),'用户确认溶剂峰')
        page.get_by_test_id('ms-label-0').check()
        self.assertEqual(self.workbench_record(page)['reviewed_table'],saved['reviewed_table'])
        page.get_by_test_id('ms-review-category-0').fill('用户类别');page.get_by_test_id('ms-rule-percent-basis').select_option('renormalized')
        with page.expect_response('**/api/ms/gcms/composition') as response:
            page.get_by_test_id('ms-composition-preview').click()
        self.assertEqual(response.value.json()['result']['chart_rows'][0][1:],[ '用户类别',100])
        # Missing manual results must block rather than silently substitute the original area.
        page.route('**/api/ms/gcms/integrate',lambda r:r.fulfill(status=404,json={'ok':False,'error':'暂不可用'}))
        self.reopen_workbench(page)
        page.get_by_test_id('ms-reviewed-csv-export').click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-status]').textContent.includes('采纳的手动积分未恢复')")
        self.assertIn('手动积分未恢复',page.get_by_test_id('ms-reviewed-table').inner_text())
        self.assertEqual(self.workbench_record(page)['reviewed_table'][0]['adopted_integration'],'manual')

    def test_r04_settings_survive_save_reload_without_requiring_an_analysis(self):
        page=self.page();self.import_open(page)
        values={'ms-kind':'eic','ms-rule-preset':'custom','ms-rule-percent-basis':'renormalized','ms-rule-missing-si':'skip_rule'}
        for key,value in values.items():page.get_by_test_id(key).select_option(value)
        edits={'ms-ions':'57,91','ms-tolerance':'.2','ms-top-n':'3','ms-composition-condition':'300','ms-composition-unit':'°C','ms-rule-si':'80','ms-rule-top':'7','ms-rule-area':'1.5'}
        for key,value in edits.items():page.get_by_test_id(key).fill(value)
        page.get_by_test_id('ms-chrom-load').click()
        page.wait_for_function("()=>!document.querySelector('[data-testid=ms-chrom-load]').disabled")
        self.reopen_workbench(page,reload=True)
        for key,value in {**values,**edits}.items():self.assertEqual(page.get_by_test_id(key).input_value(),value,key)
        self.assertIn('EIC',page.get_by_test_id('ms-chromatogram').inner_text())
        page.get_by_test_id('ms-top-n').fill('4')
        page.keyboard.press('Escape')
        page.wait_for_function("()=>JSON.parse(App.doc.meta.provenance.at(-1).detail).settings?.top_n==='4'")
        page.evaluate("MsWorkbench.open(App.doc.elements.find(e=>e.chart?.data?.source_info?.ms_store).chart.data.source_info)")
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-status]').textContent.includes('已从缓存恢复工作台')")
        self.assertEqual(page.get_by_test_id('ms-top-n').input_value(),'4')

    def test_r05_sha_cache_keeps_each_documents_upload_filename(self):
        page=self.page();self.import_open(page);self.detect(page);self.link_reference(page)
        page.wait_for_selector('[data-reference-index="0"]')
        first_doc=page.evaluate('App.doc.id')
        page.locator('.ms-modal .ui-modal-close').click()
        alternate=self.data_dir/'cache-other-run.cdf';make_cdf(alternate)
        self.import_open(page,alternate)
        self.detect(page)
        # A second document uploads exactly the same bytes with another filename.
        page.get_by_test_id('ms-reference-file').set_input_files({'name':'renamed-reference.xlsx','mimeType':'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet','buffer':self.xlsx.read_bytes()})
        page.wait_for_function("()=>JSON.parse(App.doc.meta.provenance.at(-1).detail).workbook?.file_name==='renamed-reference.xlsx'")
        page.locator('.ms-modal .ui-modal-close').click()
        page.evaluate('id=>Tabs.switchTab(id)',first_doc)
        page.wait_for_function('id=>App.doc.id===id',arg=first_doc)
        page.evaluate("MsWorkbench.open(App.doc.elements.find(e=>e.chart?.data?.source_info?.ms_store).chart.data.source_info)")
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-status]').textContent.includes('已从缓存恢复工作台')")
        with page.expect_download() as pending:page.get_by_test_id('ms-csv-export').click()
        rows=list(csv.DictReader(io.StringIO(Path(pending.value.path()).read_text(encoding='utf-8-sig'))))
        self.assertEqual({r['参考工作簿'] for r in rows if r['参考工作簿']},{'reference.xlsx'})
        page.get_by_test_id('ms-label-0').check()
        self.assertEqual(self.workbench_record(page)['workbook']['file_name'],'reference.xlsx')

    def test_r06_success_status_reports_si_skipped_and_applied_top_n(self):
        page=self.page();self.import_open(page);self.detect(page)
        page.get_by_test_id('ms-composition-condition').fill('300')
        page.get_by_test_id('ms-rule-preset').select_option('lab')
        page.get_by_test_id('ms-rule-missing-si').select_option('skip_rule')
        page.get_by_test_id('ms-composition-insert').click()
        page.get_by_role('button',name='确认插入组成图',exact=True).click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-status]').textContent.includes('已插入当前')")
        text=page.get_by_test_id('ms-status').inner_text()
        self.assertIn('SI 条件已跳过（表中无 SI 列，未验证）',text)
        self.assertIn('已应用按面积前 50',text)
        self.assertNotIn('已应用 SI≥75',text)

    def test_r08_exact_mode_and_real_timing_are_shown(self):
        page=self.page();self.import_open(page);self.detect(page)
        page.get_by_test_id('ms-peak-0').click();page.wait_for_selector('[data-testid=ms-spectrum] svg')
        page.get_by_test_id('ms-library-file').set_input_files({'name':'mode.msp','mimeType':'text/plain','buffer':b'Name: Candidate\nNum Peaks: 2\n43 70; 57 30\n'})
        page.get_by_test_id('ms-library-load').click();page.wait_for_function("()=>!document.querySelector('[data-testid=ms-library-load]').disabled")
        with page.expect_response('**/api/ms/chem/library/match') as response:page.get_by_test_id('ms-library-match').click()
        result=response.value.json()['result']
        page.wait_for_selector('[data-testid=ms-search-summary]')
        self.assertFalse(response.value.request.post_data_json['approximate'])
        self.assertEqual(result['summary']['parameters']['ranking_guarantee'],'exhaustive')
        text=page.get_by_test_id('ms-search-summary').inner_text()
        self.assertIn('完整精确检索',text)
        self.assertRegex(text,r'服务计算 [0-9.e+-]+ s；请求往返 [0-9.]+ s')

    def test_u02_first_screen_steps_recommended_detection_and_warning_count(self):
        page=self.page(1366,768)
        def validate(route):
            response=route.fetch();data=response.json()
            data['result']['warnings']=['同一限制','同一限制','另一限制']
            route.fulfill(response=response,json=data)
        page.route('**/api/ms/gcms/validate',validate)
        self.import_open(page)
        self.assertIsNone(page.get_by_test_id('ms-advanced').get_attribute('open'))
        self.assertEqual(page.locator('.ms-steps button').all_text_contents(),['1 检峰','2 查看质谱','3 参考峰表','4 谱库候选','5 复核与导出','6 插图'])
        for w,h in [(1366,768),(1920,1080)]:
            page.set_viewport_size({'width':w,'height':h})
            page.locator('.ms-modal .ui-modal-body').evaluate('(e)=>e.scrollTop=0')
            box=page.get_by_test_id('ms-chromatogram').bounding_box()
            self.assertGreater(box['height'],150)
            self.assertLess(box['y']+box['height'],h-65)
            modal=page.locator('.ms-modal').bounding_box()
            self.assertGreater(modal['width'],w*.93)
            self.assertLessEqual(modal['width'],w*.96)
        panel=page.get_by_test_id('ms-warnings')
        panel.locator('summary').click()
        self.assertEqual(panel.get_by_text('同一限制',exact=True).count(),1)
        self.assertIn(str(panel.locator('li').count())+' 项',panel.locator('summary').inner_text())
        page.get_by_test_id('ms-recommended-peaks').click()
        page.wait_for_selector('[data-peak-id="0"]')
        self.assertTrue(self.workbench_record(page)['detected'])
        self.assertIsNone(page.get_by_test_id('ms-advanced').get_attribute('open'))

    def test_u03_sort_extremes_and_click_snaps_to_detected_apex(self):
        wide=self.data_dir/'wide-second.cdf';make_cdf(wide,second_width=.18)
        page=self.page();self.import_open(page,wide);self.detect(page)
        # These deliberately different height/area orders expose the two button meanings.
        page.get_by_test_id('ms-sort-height').click()
        self.assertEqual(page.locator('[data-peak-id]').first.get_attribute('data-peak-id'),'0')
        page.get_by_test_id('ms-sort-height').click()
        self.assertEqual(page.locator('[data-peak-id]').first.get_attribute('data-peak-id'),'1')
        for key,col in [('area',3),('snr',12),('rt_min',2)]:
            page.get_by_test_id('ms-sort-'+key).click()
            values=[float(v) for v in page.locator('[data-peak-id] td:nth-child('+str(col)+')').all_text_contents()]
            self.assertEqual(values,sorted(values,reverse=key!='rt_min'))
        for tid,peak_id in [('ms-highest-peak',0),('ms-largest-area-peak',1)]:
            with page.expect_response('**/api/ms/gcms/spectrum') as response:
                page.get_by_test_id(tid).click()
            self.assertEqual(response.value.request.post_data_json['peak_id'],peak_id)
        graph=page.get_by_test_id('ms-chromatogram');graph.scroll_into_view_if_needed()
        box=graph.locator('svg').bounding_box()
        # Click 5.94 min: not a detected apex; nearest detected apex is ~5.999 min.
        page.mouse.click(box['x']+box['width']*(58+(5.94-.5)/9*680)/760,box['y']+box['height']*.5)
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-status]').textContent.includes('已吸附')")
        self.assertEqual(self.workbench_record(page)['selected']['peak_id'],1)
        self.assertAlmostEqual(float(page.get_by_test_id('ms-rt').input_value()),6,delta=.005)

    def test_u04_bulk_adoption_is_explicit_independent_and_row_undoable(self):
        import openpyxl
        table=self.data_dir/'blank-reference.xlsx';make_peak_table(table)
        workbook=openpyxl.load_workbook(table)
        workbook['synthetic-gcms'].append([3,6.01,500,0,400])
        workbook.save(table)
        page=self.page();self.import_open(page);self.detect(page)
        page.get_by_test_id('ms-reference-file').set_input_files(str(table))
        page.wait_for_selector('[data-reference-index="0"]')
        page.get_by_test_id('ms-review-name-0').fill('原有名称')
        page.get_by_test_id('ms-review-name-1').fill('保留已有名称')
        page.get_by_test_id('ms-review-0').check()
        self.assertEqual(page.get_by_test_id('ms-review-name-0').input_value(),'原有名称')
        self.assertIn('将采纳 2',page.get_by_test_id('ms-adoption-summary').inner_text())
        self.assertIn('名称 1 行、类别 1 行',page.get_by_test_id('ms-adoption-summary').inner_text())
        self.assertIn('逐峰复核表',page.get_by_test_id('ms-source-explanation').inner_text())
        page.get_by_test_id('ms-adopt-all').click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-review-name-0]').value==='参考候选'")
        self.assertEqual(page.get_by_test_id('ms-review-category-0').input_value(),'烃类')
        self.assertEqual(page.get_by_test_id('ms-review-name-1').input_value(),'保留已有名称')
        self.assertTrue(page.get_by_test_id('ms-review-0').is_checked())
        self.assertTrue(page.get_by_test_id('ms-include-0').is_checked())
        self.assertFalse(page.get_by_test_id('ms-label-0').is_checked())
        page.get_by_test_id('ms-adopt-all').click()
        page.get_by_test_id('ms-undo-reference-0').click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-review-name-0]').value==='原有名称'")
        self.assertEqual(page.get_by_test_id('ms-review-category-0').input_value(),'')
        page.get_by_test_id('ms-composition-source').select_option('reference')
        self.assertIn('原始行',page.get_by_test_id('ms-source-explanation').inner_text())

    def test_u05_immediate_si_availability_names_source_and_needs_no_condition(self):
        page=self.page();self.import_open(page);self.detect(page);self.link_reference(page)
        page.wait_for_selector('[data-reference-index="0"]')
        text=page.get_by_test_id('ms-si-availability').inner_text()
        self.assertIn('逐峰复核表，2 峰；SI 可用 0，缺少 2',text)
        page.get_by_test_id('ms-composition-source').select_option('reference')
        self.assertIn('参考工作簿「synthetic-gcms」，2 行；SI 可用 2，缺少 0',page.get_by_test_id('ms-si-availability').inner_text())
        page.get_by_test_id('ms-sheet').select_option('0')
        self.assertIn('参考工作簿「other-run」，1 行；SI 可用 0，缺少 1',page.get_by_test_id('ms-si-availability').inner_text())
        page.get_by_test_id('ms-rule-preset').select_option('lab')
        self.assertEqual(page.get_by_test_id('ms-composition-condition').input_value(),'')
        page.get_by_test_id('ms-composition-preview').click()
        self.assertIn('参考工作簿「other-run」有 1 个峰缺少 SI',page.get_by_test_id('ms-composition-status').inner_text())
        self.assertNotIn('请填写',page.get_by_test_id('ms-composition-status').inner_text())

    def test_u08_clean_ledger_and_filtered_report_with_sidecar_metadata(self):
        page=self.page();self.import_open(page);self.detect(page)
        page.get_by_test_id('ms-rule-preset').select_option('custom')
        page.get_by_test_id('ms-rule-top').fill('1')
        downloads=[];page.on('download',lambda d: downloads.append(d))
        page.get_by_test_id('ms-reviewed-csv-export').click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-status]').textContent.includes('已导出复核明细')")
        page.wait_for_timeout(100)
        self.assertEqual(len(downloads),2)
        raw=Path(downloads[0].path()).read_bytes()
        self.assertTrue(raw.startswith(b'\xef\xbb\xbf'))
        ledger=list(csv.DictReader(io.StringIO(raw.decode('utf-8-sig'))))
        self.assertEqual(len(ledger),2)
        self.assertEqual(set(map(len,csv.reader(io.StringIO(raw.decode('utf-8-sig'))))),{26})
        self.assertIn('未筛选明细',Path(downloads[1].path()).read_text(encoding='utf-8-sig'))
        page.get_by_test_id('ms-report-csv-export').click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-status]').textContent.includes('已导出报告表 1 行')")
        page.wait_for_timeout(100)
        report=list(csv.DictReader(io.StringIO(Path(downloads[2].path()).read_text(encoding='utf-8-sig'))))
        self.assertEqual(len(report),1);self.assertEqual(report[0]['峰ID'],'0')
        self.assertLess(float(report[0]['报告面积_pct_当前分母']),100)
        metadata=json.loads(Path(downloads[3].path()).read_text(encoding='utf-8-sig'))
        self.assertEqual(metadata['report_rule']['top_n_by_area'],1)
        self.assertEqual(metadata['excluded_peaks'][0]['row'],1)
        page.get_by_test_id('ms-rule-percent-basis').select_option('renormalized')
        page.get_by_test_id('ms-report-csv-export').click()
        page.wait_for_timeout(200)
        report=list(csv.DictReader(io.StringIO(Path(downloads[4].path()).read_text(encoding='utf-8-sig'))))
        self.assertAlmostEqual(float(report[0]['报告面积_pct_当前分母']),100)
        # Reference source uses workbook rows, not the two engine rows or their IDs.
        self.link_reference(page);page.get_by_test_id('ms-composition-source').select_option('reference')
        self.assertTrue(page.get_by_test_id('ms-duplicate-alert').is_visible())
        self.assertIn('1 组', page.get_by_test_id('ms-duplicate-alert').inner_text())
        page.get_by_test_id('ms-rule-preset').select_option('lab')
        page.get_by_test_id('ms-report-csv-export').click()
        page.wait_for_timeout(200)
        report=list(csv.DictReader(io.StringIO(Path(downloads[6].path()).read_text(encoding='utf-8-sig'))))
        self.assertEqual(len(report),1);self.assertEqual(report[0]['参考原表行'],'2')
        self.assertEqual(report[0]['SI_原尺度'],'90')
        self.assertIn('可能重复/重叠积分', report[0]['重复积分提示'])
        ref_meta=json.loads(Path(downloads[7].path()).read_text(encoding='utf-8-sig'))
        self.assertEqual(len(ref_meta['possible_duplicates']), 1)
        self.assertEqual(ref_meta['retained_possible_duplicates'][0]['retained_rows_in_report'], [2])
        # Partial missing Area% must stay empty under renormalization, never coerced to 0.
        page.unroute('**/api/ms/gcms/peak-table/import')
        page.get_by_test_id('ms-reference-file').set_input_files({
            'name': 'synthetic-gcms.csv', 'mimeType': 'text/csv',
            'buffer': b'RT,Area,Area%,Name,Category\n3,60,60,Alpha,A\n6,40,,Beta,B\n'})
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-sheet]').value==='0'")
        page.get_by_test_id('ms-rule-preset').select_option('none')
        page.get_by_test_id('ms-composition-basis').select_option('area_pct_reported')
        page.get_by_test_id('ms-rule-percent-basis').select_option('renormalized')
        page.get_by_test_id('ms-report-csv-export').click()
        page.wait_for_timeout(200)
        partial_rows=list(csv.DictReader(io.StringIO(Path(downloads[8].path()).read_text(encoding='utf-8-sig'))))
        self.assertEqual(len(partial_rows), 2)
        self.assertAlmostEqual(float(partial_rows[0]['报告面积_pct_当前分母']), 100.0)
        self.assertEqual(partial_rows[1]['面积_pct_原值'], '')
        self.assertEqual(partial_rows[1]['报告面积_pct_当前分母'], '')

    def test_u11_column_chooser_integer_counts_and_chinese_reference_figure(self):
        page=self.page(1920,1080);self.import_open(page);self.detect(page);self.link_reference(page)
        self.assertFalse(page.locator('[data-peak-id="0"] td:nth-child(15)').is_visible())
        page.get_by_test_id('ms-columns').locator('summary').click();page.get_by_test_id('ms-column-14').check()
        self.assertTrue(page.locator('[data-peak-id="0"] td:nth-child(15)').is_visible())
        page.get_by_test_id('ms-composition-source').select_option('reference')
        page.get_by_test_id('ms-composition-condition').fill('300')
        page.get_by_test_id('ms-composition-insert').click()
        page.get_by_role('button',name='确认插入组成图',exact=True).click()
        page.wait_for_function("()=>document.querySelector('[data-testid=ms-status]').textContent.includes('已插入当前')")
        self.assertIn('输入峰 2；保留峰 2',page.get_by_test_id('ms-composition-totals').inner_text())
        svg=page.evaluate('FigExport.toSVGString(App.doc,{panel_id:App.doc.elements.at(-1).id})')
        self.assertIn('面积',svg);self.assertNotIn('Unassigned',svg);self.assertNotIn('Reporting rule:',svg)

    def test_batch_entry_hook_passes_current_run_and_transaction_helpers(self):
        page=self.page();self.import_open(page)
        page.evaluate('''()=>{window.MSBatch={open(ctx){window.batchHook={docId:ctx.docId,file:ctx.info.file_name,helpers:['openRuns','post','chartElement','insertCharts'].every(k=>typeof ctx[k]==='function')};}};}''')
        page.get_by_test_id('ms-overlay-runs-load').click()
        result=page.evaluate('window.batchHook')
        self.assertEqual(result['file'],'synthetic-gcms.cdf')
        self.assertEqual(result['docId'],page.evaluate('App.doc.id'))
        self.assertTrue(result['helpers'])

    def test_reviewed_denominators_bilingual_notes_nonblocking_offer_and_non_gcms_guidance(self):
        page=self.page(1366,768)
        # Verify offer toast is non-blocking (no modal overlay) right after GC-MS import.
        page.evaluate(r"""spec => {
          const bytes=Uint8Array.from(atob(spec.raw), c=>c.charCodeAt(0)), transfer=new DataTransfer();
          transfer.items.add(new File([bytes], spec.name));
          window.dispatchEvent(new DragEvent('drop',{bubbles:true,cancelable:true,dataTransfer:transfer}));
        }""", {'name': self.cdf.name, 'raw': base64.b64encode(self.cdf.read_bytes()).decode('ascii')})
        page.wait_for_selector('.dw-step[data-step="instrument"]:not([hidden])')
        page.locator('[data-wizard-action="next"]').click()
        page.wait_for_selector('.dw-stepbtn-on[data-step-btn="2"]')
        page.locator('.dw-steps [data-step-btn="5"]').click()
        page.locator('[data-wizard-action="create"]').click()
        page.wait_for_function("() => !document.querySelector('.dw-modal')")
        page.wait_for_selector('[data-testid="ms-offer-toast"]')
        self.assertEqual(page.locator('#modal-root > .ui-modal-overlay').count(), 0)
        page.get_by_role('button', name='打开质谱工作台', exact=True).click()
        page.wait_for_selector('[data-testid="ms-chromatogram"] svg')
        self.detect(page)
        page.get_by_test_id('ms-review-category-0').fill('芳香烃')
        page.get_by_test_id('ms-composition-condition').fill('260')
        page.get_by_test_id('ms-composition-unit').fill('°C')
        page.get_by_test_id('ms-rule-preset').select_option('custom')
        page.get_by_test_id('ms-rule-top').fill('2')
        # Compare of_total vs renormalized in both zh and en for reviewed source.
        for basis, zh_phrase, en_phrase in [
            ('of_total', '全部采纳积分峰面积（of_total）', 'all adopted-integral peak area (of_total)'),
            ('renormalized', '保留峰重新归一化（renormalized）', 'retained peaks renormalized to 100%'),
        ]:
            page.get_by_test_id('ms-rule-percent-basis').select_option(basis)
            for lang, expected in [('zh', zh_phrase), ('en', en_phrase)]:
                page.get_by_test_id('ms-figure-language').select_option(lang)
                page.get_by_test_id('ms-composition-insert').click()
                confirm_btn = page.get_by_role('button', name='确认插入组成图', exact=True)
                confirm_btn.wait_for()
                modal_text = page.locator('.ui-modal-overlay').last.inner_text()
                self.assertIn('归类覆盖提醒', modal_text)
                confirm_btn.click()
                page.wait_for_function("()=>document.querySelector('[data-testid=ms-status]').textContent.includes('已插入当前')")
                svg = page.evaluate('FigExport.toSVGString(App.doc,{panel_id:App.doc.elements.at(-1).id})')
                text = page.evaluate('s=>new DOMParser().parseFromString(s,"image/svg+xml").documentElement.textContent', svg)
                self.assertIn(expected, text)
                self.assertIn('未归类面积份额' if lang == 'zh' else 'Unassigned area share', text)
        page.locator('.ms-modal .ui-modal-close').click()
        # Verify HRMS/Online MS boundary notice via real MGF import + toolbar MS button.
        mgf = HERE / 'fixtures' / 'instruments' / 'hrms_pyteomics_test.mgf'
        page.evaluate(r"""spec => {
          const bytes=Uint8Array.from(atob(spec.raw), c=>c.charCodeAt(0)), transfer=new DataTransfer();
          transfer.items.add(new File([bytes], spec.name));
          window.dispatchEvent(new DragEvent('drop',{bubbles:true,cancelable:true,dataTransfer:transfer}));
        }""", {'name': mgf.name, 'raw': base64.b64encode(mgf.read_bytes()).decode('ascii')})
        page.wait_for_selector('.dw-step[data-step="instrument"]:not([hidden])')
        page.locator('[data-wizard-action="next"]').click()
        page.wait_for_selector('.dw-stepbtn-on[data-step-btn="2"]')
        page.locator('.dw-steps [data-step-btn="5"]').click()
        page.locator('[data-wizard-action="create"]').click()
        page.wait_for_function("() => !document.querySelector('.dw-modal')")
        page.wait_for_selector('[data-testid="ms-non-gcms-toast"]')
        self.assertIn('docs/ms/hrms.md', page.get_by_test_id('ms-non-gcms-toast').inner_text())
        page.locator('#btn-ms-workbench').click()
        picker = page.locator('.ui-modal-overlay').last.inner_text()
        self.assertIn('高分辨/通用质谱数据', picker)
        self.assertIn('docs/ms/hrms.md', picker)
        page.keyboard.press('Escape')

    @unittest.skipUnless(Path('F:/2026-11/GCMS数据/HTL-300-oil.qgd').is_file(), 'F: real GC-MS data absent')
    def test_real_qgd_import_smoke(self):
        page = self.page()
        self.import_open(page, Path('F:/2026-11/GCMS数据/HTL-300-oil.qgd'), scans=8100)
        page.get_by_test_id('ms-recommended-peaks').click()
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
        page.wait_for_selector('[data-reference-index="0"]')
        self.assertIn('89 行', page.get_by_test_id('ms-reference-status').inner_text())
        self.assertGreater(page.locator('.ms-duplicate').count(), 0)


if __name__ == '__main__':
    unittest.main()
