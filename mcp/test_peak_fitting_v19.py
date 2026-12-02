"""XPS v1.9 model persistence and numerical contracts (synthetic inputs)."""
import json
import tempfile
import threading
import unittest
import urllib.request
import subprocess
import shutil
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from test_peak_fitting import _component
import numpy as np
from fitting import fit_peaks, fit_peaks_global, fit_peaks_series


class SeriesSelectionTests(unittest.TestCase):
    def fixture(self, moving=True):
        from test_peak_fitting import _pv
        x = np.linspace(-2, 9, 221)
        components = [_component('anchor', 0, .65, 100, 0),
                      _component('moving', 3, .65, 55, 0, 1.2),
                      _component('stable', 6.5, .65, 40, 0, 1.2)]
        for c in components:
            c['shape'] = 'gaussian'
            c['fwhm']['fixed'] = True
        components[0]['center'] = dict(value=0, bounds=[0, 0], fixed=True)
        spec = dict(background='none', components=components,
                    uncertainty={'monte_carlo': 3, 'seed': 1})
        rng = np.random.default_rng(19012)
        data = [dict(id=str(i), x=x, y=_pv(x, 0, .65, 100, 0) +
                     _pv(x, 3 + (.45*i if moving else 0), .65, 55, 0) +
                     _pv(x, 6.5, .65, 40, 0) + rng.normal(0, .05, len(x))) for i in range(3)]
        return data, spec

    def test_greedy_selects_moving_component_and_keeps_stable_shared(self):
        data, spec = self.fixture()
        result = fit_peaks_series(data, spec)
        self.assertEqual(result['shared']['offset_exceptions'], ['moving'])
        self.assertIn('stable', result['shared']['shared_offsets'])
        self.assertEqual(result['series_selection']['mode'], 'greedy_forward')
        baseline = result['series_candidates'][0]
        self.assertEqual(baseline['offset_exceptions'], [])
        self.assertGreater(baseline['bic'] - result['quality']['bic'], 10)
        self.assertIsNone(result['results']['0']['uncertainty'])
        self.assertEqual(spec['uncertainty']['monte_carlo'], 3)  # Inputs are not mutated.
        manual = fit_peaks_series(data, spec, ['moving'])
        self.assertEqual(manual['series_selection']['mode'], 'manual')
        self.assertAlmostEqual(manual['quality']['bic'], result['quality']['bic'])

    def test_equal_centers_do_not_become_exceptions(self):
        data, spec = self.fixture(moving=False)
        result = fit_peaks_series(data, spec)
        self.assertEqual(result['shared']['offset_exceptions'], [])
        self.assertTrue(all(row['bic'] >= result['quality']['bic'] - 10 for row in result['series_candidates']))

    def test_free_anchor_is_also_considered_for_release(self):
        from test_peak_fitting import _pv
        data, spec = self.fixture(moving=False)
        spec['components'][0]['center'] = dict(value=0, bounds=[-1, 1])
        x = data[0]['x']
        for i, item in enumerate(data):
            item['y'] = (_pv(x, .3*i, .65, 100, 0) + _pv(x, 3, .65, 55, 0) +
                         _pv(x, 6.5, .65, 40, 0) + .01*np.sin(x*33))
        result = fit_peaks_series(data, spec)
        self.assertEqual(result['shared']['offset_exceptions'], ['anchor'])
        self.assertIn('anchor', result['shared']['independent_offsets'])

    def test_optional_group_absent_in_first_file_still_shares_and_can_release(self):
        data, spec = self.fixture()
        # First file lacks the optional moving group; the other two must still share it initially.
        from test_peak_fitting import _pv
        import copy
        local = copy.deepcopy(spec)
        local['components'] = [c for c in local['components'] if c['id'] != 'moving']
        data[0]['spec'] = local
        x = data[0]['x']
        data[0]['y'] = _pv(x, 0, .65, 100, 0) + _pv(x, 6.5, .65, 40, 0) + .01*np.sin(x*33)
        shared = fit_peaks_series(data, spec, [])
        a, b = shared['results']['1']['components'][1], shared['results']['2']['components'][1]
        self.assertAlmostEqual(a['center'], b['center'], places=10)
        self.assertIn('offset', shared['shared']['parameters']['moving'])
        self.assertIn('offset', shared['shared']['errors']['moving'])
        result = fit_peaks_series(data, spec)
        self.assertEqual(result['shared']['offset_exceptions'], ['moving'])
        self.assertIn('moving', result['series_selection']['eligible_components'])

    def test_series_http_adapter_and_invalid_exception(self):
        import viewer
        data, spec = self.fixture()
        data = [dict(item, x=item['x'].tolist(), y=item['y'].tolist()) for item in data]
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), viewer.ViewerHandler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            url = 'http://127.0.0.1:%d/api/fit/peaks-series' % httpd.server_address[1]
            def request(exceptions):
                body = json.dumps(dict(datasets=data, spec=spec, offset_exceptions=exceptions)).encode()
                with urllib.request.urlopen(urllib.request.Request(url, data=body,
                        headers={'Content-Type': 'application/json'})) as response:
                    return json.load(response)
            self.assertEqual(request(['moving'])['result']['shared']['offset_exceptions'], ['moving'])
            with self.assertRaises(urllib.error.HTTPError) as error:
                request(['missing'])
            self.assertEqual(error.exception.code, 400)
        finally:
            httpd.shutdown(); httpd.server_close(); thread.join(3)


class ComparisonTests(unittest.TestCase):
    def test_normalization_and_interpolated_analytic_difference(self):
        if not shutil.which('node'): self.skipTest('Node unavailable')
        root = Path(__file__).resolve().parents[1]
        script = r'''
const assert = require('assert');
require('./mcp/viewer_static/app/peak-fitting.js');
function chart(id, xs, f) {return {id,name:id,chart:{data:{inline:{columns:['x','y'],rows:xs.map(x=>[x,f(x)])}},
 mapping:{x:'x',y:'y'},fit:{components:[{label:'P',area:2}]}}};}
const a=chart('a',[0,1,2,3,4],x=>2*x+4);
const b=chart('b',[.5,1,1.5,2,2.5,3,3.5,4],x=>3*x+5);
const f=PeakFitting.comparisonData;
let result=f([a,b],{mode:'difference',baseline:'a'});
assert.equal(result.provenance.grids[0].step,.5);
result.rows.filter(r=>r[2]!=='零线').forEach(r=>assert.ok(Math.abs(r[1]-(r[0]+1))<1e-10));
assert.ok(result.rows.some(r=>r[2]==='零线' && r[1]===0));
result=f([a,b],{normalization:'max',range:[1,3],offset:2});
assert.deepEqual(result.provenance.sources.map(s=>s.factor),[10,14]);
assert.equal(result.rows.find(r=>r[0]===3 && r[2]==='b [2]')[1],3);
result=f([a,b],{normalization:'intensity',energy:1.25});
assert.deepEqual(result.provenance.sources.map(s=>s.factor),[6.5,8.75]);
result=f([a,b],{normalization:'component',component:'P'});
assert.equal(result.rows[0][1],2);
assert.throws(()=>f([a,b],{normalization:'max',range:[99,100]}));
assert.throws(()=>f([a,b],{normalization:'intensity',energy:99}));
'''
        subprocess.run(['node', '-e', script], cwd=root, check=True, capture_output=True, text=True)


class MergedCarbonTests(unittest.TestCase):
    def test_merged_template_synthetic_area_recovery(self):
        from test_peak_fitting import _pv
        root = Path(__file__).resolve().parents[1]
        script = """
require('./mcp/lib/ai.js');
const refs = require('./presets/peak_references.json');
const t = refs.templates.find(t => t.id === 'xps-c1s-merged-284p8');
process.stdout.write(JSON.stringify(FigAI.templatePeakProposal(t,t.window_eV,
 {confirmedElements:['C','O','Ca','K']})));
"""
        proposal = json.loads(subprocess.check_output(['node', '-e', script], cwd=root, text=True, encoding='utf8'))
        self.assertEqual(len(proposal['components']), 6)
        self.assertNotIn('O–C=O', [c['label'] for c in proposal['components']])
        self.assertIn('CO₃²⁻/O–C=O', [c['label'] for c in proposal['components']])
        components = []
        for c in proposal['components']:
            components.append(dict(id=c['id'], label=c['label'], shape=c['shape'],
                center=dict(value=c['center'], bounds=c['center_bounds'], fixed=c['center_bounds'][0] == c['center_bounds'][1]),
                fwhm=dict(value=c['fwhm'], bounds=c['fwhm_bounds']),
                height=dict(value=40, bounds=[0,300]), eta=dict(value=.5, bounds=[0,1])))
        constraints = proposal['constraints'][:]
        for r in proposal['relations']:
            if r['default_on']:
                constraints.append(dict(type='relation', component=next(c['id'] for c in components if c['label']==r['target']),
                    reference=next(c['id'] for c in components if c['label']==r['ref']),
                    parameter=r['parameter'],op=r['op'],value=r['value'],tolerance=r.get('tolerance',0)))
        # Independent known truth, including 2:1 potassium areas, with small seeded noise.
        x = np.linspace(280,300,401)
        truth = [(284.8,1.15,180,.3),(286.25,1.15,55,.35),(287.95,1.15,30,.4),
                 (289.3,1.4,65,.3),(292.8,1.2,50,.4),(295.6,1.2,25,.4)]
        curves = [_pv(x,*p) for p in truth]
        y = sum(curves)+np.random.default_rng(1909).normal(0,.15,len(x))
        # No background in this synthetic truth; retain template-generated components and relations.
        spec = dict(background='none',window=proposal['window'],components=components,constraints=constraints)
        result = fit_peaks(x,y,spec)
        area_factor = lambda eta: (1-eta)*np.sqrt(np.pi/(4*np.log(2)))+eta*np.pi/2
        areas = np.array([w*h*area_factor(eta) for _,w,h,eta in truth])
        expected = 100*areas/sum(areas)
        self.assertTrue(result['converged'])
        self.assertEqual(result['components'][0]['center'],284.8)
        self.assertEqual(result['relation_conflicts'],[])
        for actual, target in zip(result['components'],expected):
            self.assertLess(abs(actual['area_percent']-target),3,actual['label'])


class InformationTests(unittest.TestCase):
    def test_fixed_anchor_shares_free_centers_with_component_exceptions(self):
        from test_peak_fitting import _pv
        x = np.linspace(-2, 8, 201)
        components = [_component('anchor', 0, .7, 50, 0),
                      _component('carbonate', 3, .7, 25, 0, .8),
                      _component('k', 6, .7, 15, 0, .8)]
        components[1]['label'] = 'carbonate label'
        components[0]['center'] = {'value': 0, 'bounds': [0, 0], 'fixed': True}
        for c in components:
            c['shape'] = 'gaussian'
            c['fwhm']['fixed'] = True
        spec = {'background': 'none', 'components': components}
        datasets = [{'id': str(i), 'x': x,
                     'y': _pv(x, 0, .7, 50, 0) + _pv(x, 3 + .5*i, .7, 25, 0) +
                          _pv(x, 6 - .3*i, .7, 15, 0)} for i in range(2)]
        for exception in ([], ['carbonate'], ['carbonate label'], ['carbonate', 'k']):
            with self.subTest(exception=exception):
                result = fit_peaks_global(datasets, spec, {'offset_exceptions': exception})
                a, b = [r['components'] for r in result['results'].values()]
                expected = ['carbonate', 'k'] if len(exception) == 2 else ['carbonate'] if exception else []
                self.assertEqual(result['shared']['offset_exceptions'], expected)
                self.assertEqual(result['shared']['settings']['offset_exceptions'], expected)
                self.assertEqual(result['quality']['n_free'], 8 + len(expected))
                for index, key in ((1, 'carbonate'), (2, 'k')):
                    if key in expected:
                        self.assertGreater(abs(a[index]['center'] - b[index]['center']), .2)
                        self.assertNotIn('offset', result['shared']['parameters'][key])
                        self.assertIn(key, result['shared']['independent_offsets'])
                    else:
                        self.assertAlmostEqual(a[index]['center'], b[index]['center'], places=10)
                        self.assertIn(key, result['shared']['shared_offsets'])

    def test_offset_exception_applies_to_relation_tolerance_and_doublet_reference(self):
        from test_peak_fitting import _pv
        x = np.linspace(-2, 8, 201)
        components = [_component('a', 0, .6, 50, 0), _component('b', 3, .6, 25, 0, .8),
                      _component('satellite', 6, .6, 15, 0, .8)]
        components[0]['center'] = {'value': 0, 'bounds': [0, 0], 'fixed': True}
        for c in components:
            c['shape'] = 'gaussian'
            c['fwhm']['fixed'] = True
        spec = {'background': 'none', 'components': components, 'constraints': [
            {'type': 'relation', 'component': 'b', 'reference': 'a', 'parameter': 'center',
             'op': '+', 'value': 3, 'tolerance': .8},
            {'type': 'center_offset', 'component': 'satellite', 'reference': 'b', 'offset_eV': 3}]}
        datasets = [{'id': str(i), 'x': x, 'y': _pv(x, 0, .6, 50, 0) +
                     _pv(x, 3+.5*i, .6, 25, 0) + _pv(x, 6+.5*i, .6, 15, 0)} for i in range(2)]
        shared = fit_peaks_global(datasets, spec)
        independent = fit_peaks_global(datasets, spec, {'offset_exceptions': ['b']})
        self.assertEqual(shared['shared']['shared_offsets'], ['b', 'satellite'])
        self.assertEqual(independent['shared']['independent_offsets'], ['b', 'satellite'])
        self.assertEqual(independent['quality']['n_free'], shared['quality']['n_free'] + 1)
        a, b = independent['results'].values()
        self.assertAlmostEqual(b['components'][1]['center'] - a['components'][1]['center'], .5, places=5)
        for result in independent['results'].values():
            self.assertAlmostEqual(result['components'][2]['center'] - result['components'][1]['center'], 3)

    def test_offset_exceptions_validate_component_names(self):
        x = np.linspace(-2, 2, 41)
        spec = {'background': 'none', 'components': [_component('a', 0, 1, 10, 0)]}
        for invalid in ('a', None, [True], ['unknown']):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, 'offset_exceptions'):
                fit_peaks_global([{'id': 's', 'x': x, 'y': np.ones(len(x))}], spec,
                                 {'offset_exceptions': invalid})

    def test_mc_adapts_budget_to_point_work_and_converges_above_200(self):
        from fitting.peaks import _solve, _mc_budget
        x = np.linspace(-3, 3, 61)
        y = 20*np.exp(-4*np.log(2)*x*x) + .05*np.sin(37*x)
        component = _component('a', 0, 1, 19, 0, .2)
        component['shape'] = 'gaussian'
        spec = {'background': 'none', 'components': [component],
                'uncertainty': {'monte_carlo': 3, 'seed': 19}}
        for global_mode in (False, True):
            budgets = []
            def solve(problem, initial=None, deadline=None, residual=None, max_nfev=None):
                q, jac, _, success, message = _solve(problem, initial, deadline, residual, max_nfev)
                if initial is None:
                    return q, jac, 100, success, message
                budgets.append(max_nfev)
                # Simulate a refit needing 250 evaluations: the former cap cannot converge.
                return q, jac, min(250, max_nfev), max_nfev >= 250, message
            with patch('fitting.peaks._solve', side_effect=solve):
                fitted = (fit_peaks_global([{'id': 'a', 'x': x, 'y': y}], spec)['results']['a']
                          if global_mode else fit_peaks(x, y, spec))
            self.assertEqual(budgets, [300]*3)
            self.assertEqual(fitted['uncertainty']['max_nfev'], 300)
            self.assertEqual(fitted['uncertainty']['converged'], 3)
            self.assertIsNotNone(fitted['components'][0]['area_pct_sd'])
        self.assertEqual(_mc_budget((np.zeros(3), None, 2)), 200)
        self.assertEqual(_mc_budget((np.zeros(3), None, 19000)), 20000)
        self.assertEqual(_mc_budget((np.zeros(110), None, 21000)), 22000)

    def test_relation_conflicts_ignore_subthreshold_clipping(self):
        import copy
        x = np.linspace(282, 292, 61)
        for parameter, delta, conflict_count in [('center', .0009, 0), ('center', .0011, 1),
                                                  ('height', .00004, 0), ('height', .00006, 1),
                                                  ('eta', .0000004, 0), ('eta', .0000006, 1)]:
            anchor = _component('a', 284.8, .7, 100, .2)
            target = _component('b', 288.1, .9, 50, .2)
            target['center']['bounds'] = [287.4, 288.1]
            target['height'] = {'value': 50, 'bounds': [0, 50]}
            target['eta'] = {'value': .5, 'bounds': [.1, .5]}
            for component in (anchor, target):
                for cfg in component.values():
                    if isinstance(cfg, dict): cfg['fixed'] = True
            upper = {'center': 288.1, 'height': 50, 'eta': .5}[parameter]
            reference = {'center': 284.8, 'height': 100, 'eta': .2}[parameter]
            rule = dict(type='relation', component='b', reference='a', parameter=parameter,
                        op='+' if parameter == 'center' else '*',
                        value=3.3+delta if parameter == 'center' else (upper+delta)/reference)
            spec = {'background': 'none', 'components': [anchor, target], 'constraints': [rule]}
            for global_mode in (False, True):
                with self.subTest(parameter=parameter, delta=delta, global_mode=global_mode):
                    fitted = (fit_peaks_global([{'id': 's', 'x': x, 'y': np.ones(len(x))}], copy.deepcopy(spec))['results']['s']
                              if global_mode else fit_peaks(x, np.ones(len(x)), copy.deepcopy(spec)))
                    self.assertEqual(len(fitted['relation_conflicts']), conflict_count)
                    self.assertEqual(fitted['components'][1][parameter], upper)
                    self.assertIn(parameter, fitted['components'][1]['bounds_hit'])

    def test_relations_clip_to_absolute_center_bounds_and_report_conflicts(self):
        from test_peak_fitting import _pv
        x = np.linspace(282, 292, 101)
        anchor = _component('cc', 284.8, .7, 100, .2)
        target = _component('co', 287.5, .9, 20, .2)
        target['center']['bounds'] = [287.4, 288.1]
        for component in (anchor, target):
            for cfg in component.values():
                if isinstance(cfg, dict):
                    cfg['fixed'] = True
        y = _pv(x, 284.8, .7, 100, .2) + _pv(x, 288.8, .9, 20, .2)
        rules = [
            ({'type': 'relation', 'parameter': 'center', 'op': '+', 'value': 4}, 4),
            ({'type': 'relation', 'parameter': 'center', 'op': '+', 'value': 4,
              'tolerance': .4}, 3.6),
            ({'type': 'center_offset', 'offset_eV': 4}, 4),
            ({'type': 'doublet', 'splitting_eV': 4, 'area_ratio': .5}, 4),
        ]
        for rule, offset in rules:
            spec = {'background': 'none', 'components': [anchor, target],
                    'constraints': [dict(rule, reference='cc', component='co')]}
            independent = fit_peaks(x, y, spec)
            joint = fit_peaks_global([{'id': 's', 'x': x, 'y': y}], spec)['results']['s']
            for fitted in (independent, joint):
                with self.subTest(rule=rule, joint=fitted is joint):
                    self.assertEqual(fitted['components'][1]['center'], 288.1)
                    self.assertIn('center', fitted['components'][1]['bounds_hit'])
                    self.assertEqual(len(fitted['relation_conflicts']), 1)
                    conflict = dict(fitted['relation_conflicts'][0])
                    self.assertAlmostEqual(conflict.pop('expected'), 284.8 + offset, places=8)
                    self.assertEqual(conflict, {
                        'component': 'co', 'reference': 'cc', 'parameter': 'center',
                        'actual': 288.1, 'bounds': [287.4, 288.1]})
                    np.testing.assert_allclose(fitted['components'][1]['curve'], _pv(
                        x, 288.1, fitted['components'][1]['fwhm'], fitted['components'][1]['height'], .2))

    def test_no_conflict_v19_point_estimate_is_unchanged(self):
        x = np.linspace(-3, 3, 121)
        y = 20*np.exp(-4*np.log(2)*x**2) + .1*np.sin(x*37)
        c = _component('a', .01, 1, 19, 0, .2)
        c['shape'] = 'gaussian'
        result = fit_peaks(x, y, {'background': 'none', 'components': [c]})
        self.assertEqual(result['relation_conflicts'], [])
        # Point estimates captured at 7d7a923, before clipping derived parameters.
        np.testing.assert_array_equal(
            [result['components'][0][k] for k in ('center', 'fwhm', 'height', 'eta', 'area', 'area_percent')],
            [2.0687420635822038e-12, .9999999999978043, 20.000000000032614,
             0., 21.289340388612498, 100.])

    def test_global_clamps_shifted_centers_to_component_bounds(self):
        from test_peak_fitting import _pv
        x = np.linspace(282, 294, 241)
        anchor = _component('anchor', 284.8, .7, 100, .2, .8)
        satellite = _component('satellite', 290.6, .9, 20, .2)
        satellite['center']['bounds'] = [290.3, 291.8]
        for component in (anchor, satellite):
            component['fwhm']['fixed'] = component['eta']['fixed'] = True
        spec = {'background': 'none', 'components': [anchor, satellite]}
        datasets = [{'id': str(i), 'x': x,
                     'y': _pv(x, 284.8+shift, .7, 100, .2)
                          + _pv(x, 290.6+shift, .9, 20, .2)}
                    for i, shift in enumerate((0, -.45, -.6))]
        # The shared offset plus the last two shifts puts the satellite below 290.3.
        result = fit_peaks_global(datasets, spec)
        for id_, fitted in result['results'].items():
            for component, cfg in zip(fitted['components'], spec['components']):
                lo, hi = cfg['center']['bounds']
                self.assertGreaterEqual(component['center'], lo)
                self.assertLessEqual(component['center'], hi)
            if id_ in ('1', '2'):
                self.assertIn('center', fitted['components'][1]['bounds_hit'])
            for component in fitted['components']:
                np.testing.assert_allclose(component['curve'], _pv(
                    x, component['center'], component['fwhm'], component['height'], component['eta']))

    def test_global_clamps_related_shape_parameters(self):
        x = np.linspace(-3, 6, 91)
        reference = _component('a', 0, .7, 30, .4)
        target = _component('b', 3, .7, 8, .4)
        limits = {'fwhm': [.4, 1], 'eta': [.1, .6], 'alpha': [.5, 1.5],
                  'beta': [.3, 1.5], 'gauss_fwhm': [.05, .8]}
        for component in (reference, target):
            component.update(shape='la', alpha=1, beta=1, gauss_fwhm=.5)
            for name, cfg in list(component.items()):
                if name in ('alpha', 'beta', 'gauss_fwhm'):
                    component[name] = {'value': cfg, 'fixed': True}
                elif isinstance(cfg, dict):
                    cfg['fixed'] = True
        for name, bounds in limits.items():
            target[name]['bounds'] = bounds
        spec = {'background': 'none', 'components': [reference, target],
                'constraints': [{'type': 'relation', 'reference': 'a', 'component': 'b',
                                 'parameter': name, 'op': '*', 'value': 2} for name in limits]}
        # Fixed references make each derived value exceed the target's upper bound.
        independent_result = fit_peaks(x, np.ones(len(x)), spec)
        independent = independent_result['components'][1]
        result = fit_peaks_global([{'id': 'a', 'x': x, 'y': np.ones(len(x))}], spec)
        fitted = result['results']['a']['components'][1]
        for name, (lo, hi) in limits.items():
            self.assertEqual(independent[name], hi)
            self.assertIn(name, independent['bounds_hit'])
            self.assertGreaterEqual(fitted[name], lo)
            self.assertLessEqual(fitted[name], hi)
            self.assertIn(name, fitted['bounds_hit'])
        self.assertEqual(len(independent_result['relation_conflicts']), len(limits))
        self.assertEqual(result['results']['a']['relation_conflicts'], independent_result['relation_conflicts'])

    def test_mc_counts_unconverged_refits_and_excludes_them_from_sd(self):
        from fitting.peaks import _solve
        x = np.linspace(-3, 3, 61)
        y = 20*np.exp(-4*np.log(2)*x*x) + .05*np.sin(37*x)
        component = _component('a', 0, 1, 19, 0, .2)
        component['shape'] = 'gaussian'
        spec = {'background': 'none', 'components': [component],
                'uncertainty': {'monte_carlo': 3, 'seed': 19}}
        for global_mode in (False, True):
            calls = []
            def solve(problem, initial=None, deadline=None, residual=None, max_nfev=None):
                if initial is None:
                    solved = _solve(problem)
                    calls.append(solved)
                    return solved
                self.assertIsNotNone(max_nfev)
                q, jac, nfev, _, message = calls[0]
                q = q.copy()
                q[0] += (-.01, .1, .01)[len(calls)-1]
                solved = (q, jac, nfev, len(calls) != 2, message)
                calls.append(solved)
                return solved
            with patch('fitting.peaks._solve', side_effect=solve):
                if global_mode:
                    fitted = fit_peaks_global([{'id': 'a', 'x': x, 'y': y}], spec)['results']['a']
                else:
                    fitted = fit_peaks(x, y, spec)
            self.assertEqual(fitted['uncertainty']['completed'], 3)
            self.assertEqual(fitted['uncertainty']['converged'], 2)
            self.assertEqual(fitted['uncertainty']['unconverged'], 1)
            self.assertFalse(fitted['uncertainty']['timed_out'])
            self.assertAlmostEqual(fitted['components'][0]['center_sd'], np.sqrt(2)*.01)

    def test_tolerant_relation_preserves_supplied_initial_offset(self):
        from fitting.peaks import _fit_problem
        spec = {'background':'none','components':[_component('a',0,1,30,0,.2),_component('b',1.8,1,8,0,.2)],
                'constraints':[{'type':'relation','component':'b','reference':'a','parameter':'center',
                                'op':'+','value':2,'tolerance':.5}]}
        problem = _fit_problem(np.linspace(-3,5,81),np.ones(81),spec)
        self.assertAlmostEqual(problem['expand'](problem['initial'])['b']['center'],1.8)

    def test_mc_time_limit_is_explicit_and_default_remains_30(self):
        from fitting.peaks import _mc_settings
        self.assertEqual(_mc_settings({'uncertainty': {'monte_carlo': 50}}), (50,None,30))
        self.assertEqual(_mc_settings({'uncertainty': {'monte_carlo': 50,'time_limit_seconds':1800}}), (50,None,1800))
        for invalid in (0,-1,True,float('inf'),'1800'):
            with self.assertRaises(ValueError):
                _mc_settings({'uncertainty': {'time_limit_seconds': invalid}})
        x = np.linspace(-3,3,61)
        y = 20*np.exp(-4*np.log(2)*x*x)+.05*np.sin(37*x)
        component = _component('a',0,1,19,0,.2)
        component['shape']='gaussian'
        spec={'background':'none','components':[component],
              'uncertainty':{'monte_carlo':2,'seed':19,'time_limit_seconds':5}}
        result=fit_peaks(x,y,spec)
        self.assertEqual(result['uncertainty']['time_limit_seconds'],5)
        self.assertEqual(result['uncertainty']['completed'],2)
        joint=fit_peaks_global([{'id':'a','x':x,'y':y},{'id':'b','x':x,'y':y}],spec)
        self.assertTrue(all(r['uncertainty']['completed']==2 and r['uncertainty']['time_limit_seconds']==5
                            for r in joint['results'].values()))

    def test_global_respects_per_sample_optional_components(self):
        import copy
        x = np.linspace(-3, 6, 181)
        a = _component('a', 0, 1, 30, 0, .2)
        b = _component('optional', 3, 1, 8, 0, .2)
        a['shape'] = b['shape'] = 'gaussian'
        full = {'background': 'none', 'components': [a,b]}
        small = copy.deepcopy(full); small['components'] = small['components'][:1]
        y1 = 30*np.exp(-4*np.log(2)*x**2)
        y2 = y1 + 8*np.exp(-4*np.log(2)*(x-3)**2)
        result = fit_peaks_global([{'id':'full','x':x,'y':y2,'spec':full},
                                  {'id':'small','x':x,'y':y1,'spec':small}], full)
        self.assertEqual([c['id'] for c in result['results']['small']['components']], ['a'])
        self.assertEqual(len(result['results']['full']['components']), 2)
        self.assertGreater(result['results']['small']['r_squared'], .9999)
        self.assertGreater(result['results']['full']['r_squared'], .9999)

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
    def test_k_ca_template_proposals_recover_synthetic_doublets(self):
        from test_peak_fitting import _pv
        if not shutil.which('node'):
            self.skipTest('Node unavailable')
        root = Path(__file__).resolve().parents[1]
        script = r'''
const fs=require('fs');
require('./mcp/lib/ai.js');
const refs=JSON.parse(fs.readFileSync('presets/peak_references.json','utf8'));
console.log(JSON.stringify(['xps-k2p','xps-ca2p'].map(id=>{
 const t=refs.templates.find(t=>t.id===id);
 return FigAI.templatePeakProposal(t,t.window_eV);
})));
'''
        proposals = json.loads(subprocess.run(['node', '-e', script], cwd=root, check=True,
            capture_output=True, text=True, encoding='utf-8').stdout)
        for proposal, center, gap in zip(proposals, (292.7, 347.2), (2.8, 3.5)):
            x = np.linspace(*proposal['window'], 601)
            y = _pv(x, center, 1.2, 100, .4) + _pv(x, center+gap, 1.2, 50, .4)
            if len(proposal['components']) == 3:
                self.assertTrue(proposal['components'][2]['label'].startswith('C 1s'))
                y += _pv(x, 289.5, 1.6, 30, .4)
            else:
                self.assertEqual(len(proposal['components']), 2)
            components = []
            for c in proposal['components']:
                components.append(dict(id=c['id'], label=c['label'], shape=c['shape'],
                    center={'value': c['center'], 'bounds': c['center_bounds']},
                    fwhm={'value': c['fwhm'], 'bounds': c['fwhm_bounds']}, height=80, eta=.5))
            result = fit_peaks(x, y + .02*np.sin(x*31), {'background': 'none',
                'components': components, 'constraints': proposal['constraints']})
            self.assertTrue(result['converged'])
            a, b = result['components'][:2]
            self.assertLess(abs(a['center'] - center), .1)
            self.assertLess(abs(b['center'] - center - gap), .1)
            self.assertLess(abs(b['area']/a['area']/.5 - 1), .1)
            if len(components) == 3:
                self.assertLess(abs(result['components'][2]['center'] - 289.5), .1)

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
                invalid=dict(body,spec={'components':'not a component list'})
                with self.assertRaises(urllib.error.HTTPError) as error:
                    request('POST',invalid)
                self.assertEqual(error.exception.code,400)
                self.assertEqual(request('GET')['templates'],[first])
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
