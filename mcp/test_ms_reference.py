"""Known one-run reference truth plus optional external real-data checks."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent/'py'))
from ms import chromatography as gc, dispatch, gcms_reference as reference, library, store

DATA = Path('F:/2026-11/GCMS数据/分析/_ms_data')
LIBRARY = Path('C:/Users/Administrator/AppData/Local/Temp/mslib/kovats.msp')


class ReferenceTests(unittest.TestCase):
    def test_shift_ratios_missing_and_no_duplicate_assignment(self):
        engine = [{'id':0,'rt_min':1.02,'area':2,'height':20},
                  {'id':1,'rt_min':2.02,'area':4,'height':40},
                  {'id':2,'rt_min':4,'area':6,'height':60}]
        refs = [{'rt_min':1,'area':120,'height':10}, {'rt_min':2,'area':240,'height':20},
                {'rt_min':2.03,'area':5,'height':5}, {'rt_min':3,'area':None}]
        out = reference.compare(engine,refs,0.05)
        self.assertEqual(out['statistics']['matched'],2)
        self.assertEqual(len(out['unmatched_engine']),1)
        self.assertEqual(len(out['unmatched_reference']),2)
        self.assertAlmostEqual(out['matches'][0]['delta_rt_min'],.02)
        self.assertAlmostEqual(out['matches'][0]['area_ratio'],1/60)
        self.assertEqual(out['matches'][0]['height_ratio'],2)
        self.assertAlmostEqual(out['statistics']['reference_matched_fraction'],.5)
        self.assertIsNone(out['matches'][3]['engine_peak'])
        json.dumps(out,allow_nan=False)

    def test_maximum_cardinality_before_nearest_distance(self):
        out = reference.compare([{'rt_min':1.04}, {'rt_min':.96}],
                                [{'rt_min':1}, {'rt_min':1.08}],.05)
        self.assertEqual(out['statistics']['matched'],2)

    def test_route_synthetic_split_merged_and_shifted_peaks(self):
        with tempfile.TemporaryDirectory() as temp:
            rt = np.linspace(0,5,1001)
            signal = sum(a*np.exp(-.5*((rt-c)/w)**2) for c,a,w in [(1.02,100,.04),(2.02,80,.04),(3.5,100,.15)])
            scans = {'rt_min':rt,'mz':np.tile([43.],len(rt)),'intensity':signal,
                     'offsets':np.arange(len(rt)+1),'ms_level':np.ones(len(rt),int),
                     'polarity':np.ones(len(rt),int),'centroided':np.ones(len(rt),bool)}
            sha = '9'*64
            store.capture({'source':{'sha256':sha}, 'ms_scans':scans},temp)
            # Ref misses one resolved engine peak and splits the broad engine peak.
            rows = [{'rt_min':1,'area':10,'height':100}, {'rt_min':3.48,'area':10},
                    {'rt_min':3.52,'area':10}, {'rt_min':4.5,'area':10}]
            body = {'sha256':sha,'reference_peaks':rows,
                    'parameters':{'baseline_method':'none','smooth_window':0}}
            pending = dispatch('gcms/compare-reference',body,{'data_dir':temp})
            self.assertTrue(pending['requires_confirmation'])
            out = dispatch('gcms/compare-reference',{**body,'confirmed':True},{'data_dir':temp})
            self.assertEqual(out['statistics']['engine_peaks'],3)
            self.assertEqual(out['statistics']['matched'],2)
            self.assertEqual(len(out['unmatched_engine']),1)
            self.assertEqual(len(out['unmatched_reference']),2)
            self.assertAlmostEqual(out['matches'][0]['delta_rt_min'],.02)
            self.assertIn('经验默认值',out['summary']['defaults_basis'])

    def test_empty_and_invalid_reference(self):
        out = reference.compare([],[])
        self.assertIsNone(out['statistics']['reference_matched_fraction'])
        self.assertIsNone(out['statistics']['area_ratio']['median'])
        for rows in ([{'rt_min':float('nan')}], [{'rt_min':1,'area':-1}]):
            with self.assertRaises(ValueError): reference.compare([],rows)


@unittest.skipUnless(DATA.exists() and LIBRARY.exists(), '真实 GC-MS 数据或外部 EI 库未安装')
class RealDataTests(unittest.TestCase):
    def test_real_twenty_queries_fast_equals_exhaustive_2000(self):
        index = json.loads((DATA/'index.json').read_text(encoding='utf8'))
        sha = index['HTL-260-oil.qgd']['sha256']
        scans = store.load(DATA,sha)
        p = gc.parameters('gcms-product-screen', {'spectrum_bin_da':1.0})
        raw = gc.chromatogram(scans,kind='tic',ions=[],tolerance=.5,tolerance_unit='Da')
        detected = gc.detect_peaks(scans['rt_min'],raw,p=p)['peaks']
        with tempfile.TemporaryDirectory() as temp:
            loaded = library.load(path=LIBRARY,data_dir=temp)
            self.assertEqual(loaded['diagnostics']['records_seen'],28220)
            self.assertEqual(len(loaded['records'])+loaded['diagnostics']['records_skipped'],28220)
            selected = np.linspace(0,len(loaded['records'])-1,2000,dtype=int)
            sample = {'records':[loaded['records'][i] for i in selected]}
            for i in np.linspace(0,len(detected)-1,20,dtype=int):
                peak = detected[i]
                q = gc.peak_spectrum(scans,apex=peak['apex_index'],start=peak['start_index'],end=peak['end_index'],
                    apex_scans=p['apex_scans'],background_scans=p['background_scans'],
                    background_gap_scans=p['background_gap_scans'],bin_da=p['spectrum_bin_da'],centroid_confirmed=False,
                    min_relative_intensity=0)['query_peaks']
                # Preserve the phase-2 sampled recall regression on its original inputs.
                # New preparation/grouping recall is measured separately, not guaranteed by finite K.
                fast = library.match(q,sample,group_duplicates=False)
                exact = library.match(q,sample,exhaustive=True,group_duplicates=False)
                self.assertEqual([h['id'] for h in fast['hits']], [h['id'] for h in exact['hits']])
                np.testing.assert_allclose([h['score'] for h in fast['hits']], [h['score'] for h in exact['hits']])


if __name__=='__main__': unittest.main()
