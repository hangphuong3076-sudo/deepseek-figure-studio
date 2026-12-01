import copy
import base64
import json
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import numpy as np

from test_xps_elements import _dataset
from instruments.xps_drift import check_drift
from instruments.xps_drift import normalize_region


class DriftTests(unittest.TestCase):
    def test_import_tool_and_both_http_payloads(self):
        import server
        import viewer
        path = Path(__file__).parent / 'fixtures/instruments/vamas_4899130_3rd.vms'
        raw = path.read_bytes()
        body = {'file_name': path.name, 'data_base64': base64.b64encode(raw).decode()}
        expected = server.tool_figure_open_instrument(body)['drift']
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), viewer.ViewerHandler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            for data, headers, suffix in [
                (json.dumps(body).encode(), {'Content-Type': 'application/json'}, ''),
                (raw, {'Content-Type': 'application/octet-stream'}, '?file_name=' + path.name),
            ]:
                req = urllib.request.Request('http://127.0.0.1:%d/api/instrument/open%s' %
                    (httpd.server_address[1], suffix), data=data, headers=headers)
                with urllib.request.urlopen(req) as response:
                    self.assertEqual(json.load(response)['drift'], expected)
        finally:
            httpd.shutdown(); httpd.server_close(); thread.join(3)

    def test_shift_and_area_loss(self):
        x = np.linspace(280, 290, 501)
        y = 3 + np.exp(-4 * np.log(2) * ((x - 284.8) / 0.8)**2) * 100
        dataset = _dataset(['C 1s', 'C1s Scan 2', 'C1s Region 3'], np.column_stack((x, y)).tolist())
        for block in dataset['blocks']:
            block['acquisition'] = {'scans': 1, 'dwell_s': 0.1, 'pass_energy': 40, 'step_ev': 0.02}
        dataset['blocks'][1]['rows'] = np.column_stack((x + 0.3, y)).tolist()
        dataset['blocks'][2]['rows'] = np.column_stack((x, 3 + (y - 3) * 0.85)).tolist()
        dataset['blocks'][2]['time'] = '2026-12-01T12:00:00'
        group, = check_drift(dataset)['groups']
        self.assertEqual(len(group['flags']), 2)
        self.assertAlmostEqual(group['delta_be'], 0.3)
        self.assertAlmostEqual(group['area_change_pct'], 15)
        self.assertEqual(group['blocks'][2]['time'], '2026-12-01T12:00:00')
        dataset['blocks'] = [copy.deepcopy(dataset['blocks'][0]) for _ in range(3)]
        self.assertEqual(check_drift(dataset)['groups'][0]['flags'], [])
        dataset['blocks'] = dataset['blocks'][:1]
        self.assertEqual(check_drift(dataset)['groups'], [])

    def test_acquisition_normalization_and_unavailable_comparisons(self):
        x = np.linspace(280, 290, 501)
        y = 3 + 100 * np.exp(-((x - 285) / 0.8)**2)
        dataset = _dataset(['C', 'C1s'], np.column_stack((x, y)).tolist())
        for block, scans in zip(dataset['blocks'], (1, 2)):
            block['acquisition'] = {'scans': scans, 'dwell_s': 0.1, 'pass_energy': 40, 'step_ev': 0.02}
            block['rows'] = np.column_stack((x, y * scans)).tolist()
        dataset['blocks'][1]['acquisition']['step_ev'] = 0.0199999999999999
        group, = check_drift(dataset)['groups']
        self.assertAlmostEqual(group['area_change_pct'], 0)
        self.assertEqual(group['flags'], [])
        # Counts/s data must not be divided by scans or dwell time again.
        for block in dataset['blocks']:
            block['columns'][1]['unit'] = 'counts / s'
            block['rows'] = np.column_stack((x, y)).tolist()
        self.assertAlmostEqual(check_drift(dataset)['groups'][0]['area_change_pct'], 0)
        dataset['blocks'][1]['acquisition']['pass_energy'] = 80
        group, = check_drift(dataset)['groups']
        self.assertEqual(group['area_status'], '采集参数不同，未比较面积')
        self.assertIsNone(group['area_change_pct'])
        self.assertEqual(group['flags'], [])
        dataset['blocks'][1]['acquisition']['pass_energy'] = 40
        dataset['blocks'][1]['acquisition']['step_ev'] = 0.1
        self.assertEqual(check_drift(dataset)['groups'][0]['area_status'], '采集参数不同，未比较面积')
        del dataset['blocks'][1]['acquisition']['scans']
        dataset['blocks'][1]['rows'] = np.column_stack((x + 0.3, y)).tolist()
        group, = check_drift(dataset)['groups']
        self.assertEqual(group['area_status'], '无法比较（缺少扫描次数/驻留时间）')
        self.assertIsNone(group['area_change_pct'])
        self.assertEqual(group['flags'], ['可能荷电漂移'])

    def test_nonoverlapping_and_kinetic_axes(self):
        self.assertEqual(normalize_region('K'), normalize_region('K 2p Scan 2'))
        self.assertEqual(normalize_region('O'), 'o1s')
        self.assertEqual(normalize_region('Pt 4f7/2'), 'pt4f')
        x = np.linspace(280, 290, 51)
        ds = _dataset(['C', 'C1s'], np.column_stack((x, 2 + np.exp(-(x - 285)**2))).tolist())
        ds['blocks'][1]['rows'] = [[x + 10, y] for x, y in ds['blocks'][1]['rows']]
        self.assertEqual(check_drift(ds)['groups'], [])
        ds['blocks'][1] = copy.deepcopy(ds['blocks'][0])
        ds['acquisition']['source_energy'] = {'value': 1486.6}
        for block in ds['blocks']:
            block['columns'][0]['quantity'] = 'kinetic_energy'
            block['columns'][0]['name'] = 'Kinetic energy'
            block['rows'] = [[1486.6-x, y] for x, y in block['rows']]
        group, = check_drift(ds)['groups']
        self.assertAlmostEqual(group['blocks'][0]['peak_be'], 285)


if __name__ == '__main__':
    unittest.main()
