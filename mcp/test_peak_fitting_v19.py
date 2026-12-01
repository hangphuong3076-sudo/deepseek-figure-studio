"""XPS v1.9 model persistence and numerical contracts (synthetic inputs)."""
import json
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from test_peak_fitting import _component
import numpy as np
from fitting import fit_peaks, fit_peaks_global


class InformationTests(unittest.TestCase):
    def test_aic_bic_use_residual_and_actual_free_count(self):
        x = np.linspace(-3, 3, 121)
        y = 20 * np.exp(-4 * np.log(2) * x**2) + .1 * np.sin(x * 37)
        c = _component('a', .01, 1, 19, 0, .2)
        c['shape'] = 'gaussian'
        spec = {'background': 'none', 'components': [c]}
        result = fit_peaks(x, y, spec)
        self.assertEqual(result['n_free'], 3)
        def check(result, residual, n, k):
            log = n * np.log(np.sum(np.asarray(residual)**2) / n)
            self.assertAlmostEqual(result['aic'], log + 2*k)
            self.assertAlmostEqual(result['bic'], log + k*np.log(n))
        check(result, result['residual'], len(x), 3)
        global_result = fit_peaks_global([{'id': str(i), 'x': x, 'y': y+i*.01} for i in range(2)], spec)
        residual = sum((r['residual'] for r in global_result['results'].values()), [])
        self.assertEqual(global_result['quality']['n_free'], 5)
        check(global_result['quality'], residual, len(x)*2, 5)


class TemplateTests(unittest.TestCase):
    def test_user_template_http_roundtrip_and_default(self):
        import viewer
        with tempfile.TemporaryDirectory() as tmp, patch.object(viewer.FIGPATHS, 'data_dir', return_value=Path(tmp)):
            httpd = ThreadingHTTPServer(('127.0.0.1', 0), viewer.ViewerHandler)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            url = 'http://127.0.0.1:%d/api/xps/user-templates' % httpd.server_address[1]
            def request(method, body=None):
                req = urllib.request.Request(url, method=method,
                    data=json.dumps(body).encode() if body is not None else None,
                    headers={'Content-Type': 'application/json'})
                with urllib.request.urlopen(req) as response:
                    return json.load(response)
            try:
                body = dict(name='My model', region='C 1s Scan 2', default=True,
                    spec={'components': [_component('c', 284.8, 1, 100, .5, .2)]},
                    model={'components': [{'id': 'c', 'expressions': {'center': 'fix'}}]},
                    source={'chart': 'synthetic', 'software': {'version': 'test'}})
                first = request('POST', body)['template']
                self.assertEqual(first['region'], 'c1s')
                self.assertEqual(request('GET')['templates'], [first])
                second = request('POST', body)['template']
                records = request('GET')['templates']
                self.assertFalse(records[0]['default'])
                self.assertTrue(records[1]['default'])
                self.assertEqual(records[1]['model'], body['model'])
                for record in (first, second):
                    request('DELETE', {'id': record['id']})
                self.assertEqual(request('GET')['templates'], [])
            finally:
                httpd.shutdown(); httpd.server_close(); thread.join(3)
