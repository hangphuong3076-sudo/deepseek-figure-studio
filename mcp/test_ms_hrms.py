"""Deterministic ground truth, codec contracts, and instrument detection regressions."""
import base64
import itertools
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
import zlib

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "py"))
import instruments
import ms
from ms import spectrum as sp, store
from ms.routes_hrms import TEMPLATES

FIXTURES = HERE / "fixtures" / "instruments"


def encoded(array, bits, compressed, endian="<"):
    raw = np.asarray(array, dtype=endian+"f"+str(bits//8)).tobytes()
    return base64.b64encode(zlib.compress(raw) if compressed else raw).decode()


def mzml_bytes(x, y, bits=64, compressed=False, indexed=False, count=1,
                codec=None, profile=False, unit="UO:0000010", refs=False):
    def cv(code, name="", value="", extra=""):
        return '<cvParam accession="%s" name="%s" value="%s" %s/>' % (code, name, value, extra)
    array_cv = cv("MS:1000521" if bits == 32 else "MS:1000523")
    array_cv += cv(codec or ("MS:1000574" if compressed else "MS:1000576"),
                   "MS-Numpress linear prediction compression" if codec else "")
    groups = '<referenceableParamGroupList><referenceableParamGroup id="encoding">'+array_cv+'</referenceableParamGroup></referenceableParamGroupList>' if refs else ""
    arrays = ""
    for code, data in (("MS:1000514", x), ("MS:1000515", y)):
        arrays += '<binaryDataArray>'+cv(code)+('<referenceableParamGroupRef ref="encoding"/>' if refs else array_cv)+'<binary>'+encoded(data,bits,compressed)+'</binary></binaryDataArray>'
    scans = []
    for i in range(count):
        scans.append('<spectrum index="%d" defaultArrayLength="%d">' % (i,len(x)) +
            cv("MS:1000511", value=1 if i%2 == 0 else 2)+cv("MS:1000128" if profile else "MS:1000127")+
            cv("MS:1000130" if i%2 == 0 else "MS:1000129")+
            '<scanList><scan>'+cv("MS:1000016", value=60*(i+1), extra='unitAccession="%s"' % unit)+'</scan></scanList>'+
            '<precursorList><precursor><selectedIonList><selectedIon>'+cv("MS:1000744", value=456.78)+
            '</selectedIon></selectedIonList></precursor></precursorList><binaryDataArrayList>'+arrays+'</binaryDataArrayList></spectrum>')
    xml = '<mzML xmlns="http://psi.hupo.org/ms/mzml" version="1.1.0">'+groups+'<run><spectrumList>'+''.join(scans)+'</spectrumList></run></mzML>'
    return (('<indexedmzML>'+xml+'</indexedmzML>') if indexed else xml).encode()


def mzxml_bytes(x, y, bits, compressed, nested=False):
    def scan(num):
        return ('<scan num="%d" msLevel="%d" polarity="+" centroided="1" retentionTime="PT1M30S" peaksCount="%d"><precursorMz>400.2</precursorMz><peaks precision="%d" byteOrder="network" pairOrder="m/z-int" compressionType="%s">%s</peaks>' %
                (num,num,len(x),bits,"zlib" if compressed else "none",encoded(np.column_stack((x,y)),bits,compressed,">")))
    scans = scan(1)+(scan(2)+"</scan>" if nested else "")+"</scan>"
    return ('<mzXML xmlns="http://sashimi.sourceforge.net/schema_revision/mzXML_3.2"><msRun>'+scans+'</msRun></mzXML>').encode()


class ReaderTests(unittest.TestCase):
    def test_mzml_all_binary_encodings_index_and_reference_groups(self):
        x, y = [100.125, 101.25, 900.5], [10.5, 20.25, 30.75]
        for bits, compressed, indexed, refs in itertools.product((32,64),(False,True),(False,True),(False,True)):
            with self.subTest(bits=bits,zlib=compressed,indexed=indexed,refs=refs):
                raw = mzml_bytes(x,y,bits,compressed,indexed,count=2,refs=refs)
                d = instruments.read(raw, "sample.mzML")
                self.assertEqual(d["technique"], "ms")
                s = d["ms_scans"]
                np.testing.assert_array_equal(s["mz"], x+x)
                np.testing.assert_array_equal(s["intensity"], y+y)
                np.testing.assert_array_equal(s["rt_min"], [1,2])
                np.testing.assert_array_equal(s["ms_level"], [1,2])
                np.testing.assert_array_equal(s["polarity"], [1,-1])
                np.testing.assert_array_equal(s["precursor_mz"], [456.78]*2)
                self.assertEqual([b["id"] for b in d["blocks"]], ["spectrum","tic"])

    def test_mzml_profile_time_units_and_corrupt_codecs(self):
        d = instruments.read(mzml_bytes([100,101],[10,20],profile=True,unit="UO:0000031"),"x.mzML")
        self.assertFalse(d["ms_scans"]["centroided"][0])
        self.assertEqual(d["ms_scans"]["rt_min"][0],60)
        for codec in ("MS:1002312","MS:1002313","MS:1002314","MS:1002746","MS:1999999"):
            with self.subTest(codec=codec), self.assertRaisesRegex(ValueError,codec):
                instruments.read(mzml_bytes([100,101],[10,20],codec=codec),"x.mzML")
        with self.assertRaisesRegex(ValueError,"单位"):
            instruments.read(mzml_bytes([100,101],[10,20],unit="UO:bogus"),"x.mzML")
        raw = mzml_bytes([100,101],[10,20]).replace(b'defaultArrayLength="2"',b'defaultArrayLength="3"')
        with self.assertRaisesRegex(ValueError,"长度"):
            instruments.read(raw,"x.mzML")
        with self.assertRaisesRegex(ValueError,"DTD/entity"):
            instruments.read(b'<!DOCTYPE mzML><mzML version="1.1.0"/>',"x.mzML")

    def test_mzxml_network_float_zlib_nested_order(self):
        for bits, compressed in itertools.product((32,64),(False,True)):
            raw = mzxml_bytes([123.125,456.5],[10.25,4000.5],bits,compressed,nested=True)
            d = instruments.read(raw,"x.mzXML")
            s=d["ms_scans"]
            np.testing.assert_array_equal(s["mz"],[123.125,456.5]*2)
            np.testing.assert_array_equal(s["intensity"],[10.25,4000.5]*2)
            np.testing.assert_array_equal(s["ms_level"],[1,2])
            np.testing.assert_array_equal(s["rt_min"],[1.5,1.5])
        with self.assertRaisesRegex(ValueError,"network"):
            instruments.read(raw.replace(b'byteOrder="network"',b'byteOrder="little"'),"x.mzXML")

    def test_mgf_metadata_and_precursor_charge_not_fragment_charge(self):
        raw=b'CHARGE=2+ and 3+\nBEGIN IONS\nTITLE=abc\nPEPMASS=500.25 800\nCHARGE=3-\nRTINSECONDS=120\n100 10\n101 20\nEND IONS\n'
        d=instruments.read(raw,"sample.mgf")
        s=d["ms_scans"]
        self.assertEqual(s["polarity"][0],-1)
        self.assertEqual(s["precursor_mz"][0],500.25)
        self.assertEqual(s["rt_min"][0],2)
        self.assertEqual(d["acquisition"]["scan_metadata"][0]["title"],"abc")
        self.assertEqual(d["acquisition"]["scan_metadata"][0]["charge"],"3-")
        with self.assertRaisesRegex(ValueError,"END IONS"):
            instruments.read(raw.replace(b'END IONS',b''),"sample.mgf")

    def test_public_apache_fixtures(self):
        for name, expected in (("hrms_pyteomics_test.mzML",[19914,19914]),("hrms_pyteomics_test.mgf",[6,6])):
            d=instruments.read((FIXTURES/name).read_bytes(),name)
            np.testing.assert_array_equal(np.diff(d["ms_scans"]["offsets"]),expected)
            self.assertGreater(d["ms_scans"]["intensity"].max(),100)
        # Public mzXML sample is v2.0; exercise its real binary payload under
        # the v3.2 namespace, documenting that this is not a native v3 fixture.
        raw=(FIXTURES/"hrms_pyteomics_test.mzXML").read_bytes()
        with self.assertRaisesRegex(ValueError,"3.x"):
            instruments.read(raw,"public.mzXML")
        d=instruments.read(raw.replace(b'mzXML_2.0',b'mzXML_3.2'),"public-adapted.mzXML")
        self.assertGreater(len(d["ms_scans"]["rt_min"]),1)
        self.assertGreater(d["ms_scans"]["intensity"].max(),1000)

    def test_text_requires_mass_evidence_not_generic_csv(self):
        for raw,name in ((b'm/z,Intensity\n100.25,12\n101.5,40\n',"export.csv"),
                         (b'100.25\t12\n101.5\t40\n',"copy_hrms.txt")):
            d=instruments.read(raw,name)
            np.testing.assert_array_equal(d["ms_scans"]["mz"],[100.25,101.5])
        self.assertEqual(instruments.detect("values.csv",b'x,y\n1,2\n3,4\n',16),[])
        self.assertEqual(instruments.detect("values.txt",b'100 10\n101 20\n',16),[])

    def test_all_existing_fixture_detection_unchanged(self):
        # Baseline captured before adding HRMS readers, including non-text raw.
        expected = {
          "autolab_nova_ascii_fisicoquimica_eis.txt":"autolab_nova_ascii",
          "autolab_nova_ascii_julschleinitz_cv.txt":"autolab_nova_ascii",
          "autolab_nova_ascii_theher_lsv.txt":"autolab_nova_ascii",
          "autosorb_18850109.txt":"autosorb_text", "biologic_15747202_110MG09_C02.mpr":"biologic_mpr",
          "biologic_7245929.mpt":"biologic_mpt", "brml_10891027_Pentalofos.brml":"bruker_brml",
          "bruker_1318499_Clinker.raw":"bruker_raw", "bruker_opus_brukeropus.0":"bruker_opus",
          "bruker_raw_5013537_cooling2.raw":"bruker_raw", "chi_cv_ecat_mit.txt":"chi_text_cv",
          "chi_impedance_mit.txt":"chi_bin_txt", "edax_13834660_Fig1.spc":"edax_spc",
          "emsa_4986420_JRCNM62001a.msa":"emsa_msa", "gamry_7245929.DTA":"gamry_dta",
          "jcamp_lancashire.jdx":"jcamp_dx", "micromeritics_text_cheminfo.csv":"micromeritics_text",
          "micromeritics_text_gemini_cheminfo.txt":"micromeritics_text", "micromeritics_text_greenh2.txt":"micromeritics_text",
          "netzsch_4958743.txt":"netzsch_text", "neware_14205654.ndax":"neware_ndax",
          "nicolet_10885924.SPA":"nicolet_spa", "renishaw_4060237_mislabeled.wdf":None,
          "rigaku_17575248_Gyp-AFS-Coated.ras":"rigaku_ras", "rigaku_rasx_18768870_V22138B.rasx":"rigaku_rasx",
          "thermo_avantage_1436_Interior.xlsx":"thermo_avantage", "uvvis_text_cary300_rgiessmann.csv":"uvvis_text",
          "uvvis_text_cary50_wrighttools.csv":"uvvis_text", "uvvis_text_uvprobe_parafac.txt":"uvvis_text",
          "uvvis_text_uvprobe_taucauto.txt":"uvvis_text", "vamas_4899130_3rd.vms":"vamas",
          "xrdml_1291900_Cu_calcite.xrdml":"panalytical_xrdml"}
        for name,format_id in expected.items():
            with self.subTest(name=name):
                raw=(FIXTURES/name).read_bytes()
                self.assertEqual([c["format_id"] for c in instruments.detect(name,raw[:65536],len(raw))],
                                 [format_id] if format_id else [])

    def test_vendor_recommendation_preserves_xrd(self):
        for name in ("thermo.raw","bruker.d","waters.raw","sciex.wiff","bruker.d.zip"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError,"msconvert.*peakPicking"):
                instruments.read(b'proprietary',name)

    def test_streaming_large_synthetic_mzml(self):
        raw=mzml_bytes(np.linspace(100,1000,500),np.arange(500.),count=3000)
        started=time.perf_counter()
        d=instruments.read(raw,"large.mzML")
        elapsed=time.perf_counter()-started
        self.assertEqual(len(d["ms_scans"]["mz"]),1500000)
        self.assertEqual(d["acquisition"]["scan_count"],3000)
        print("HRMS_STREAM %.2f MiB / 3000 scans / 1500000 points: %.3f s" % (len(raw)/2**20,elapsed))


class SignalTests(unittest.TestCase):
    def test_metadata_overrides_heuristic_and_rule_is_exposed(self):
        x=np.linspace(100,101,1001); y=20+100*np.exp(-.5*((x-100.5)/.02)**2)
        self.assertFalse(sp.detect_mode(x,y)["centroided"])
        self.assertTrue(sp.detect_mode(x,y,True)["centroided"])
        self.assertEqual(sp.detect_mode(x,y,True)["source"],"metadata")
        self.assertIn("16",sp.detect_mode(x,y)["rule"])

    def test_profile_apex_width_resolution_and_area_ground_truth(self):
        x=np.linspace(99.9,100.1,401); center=100.00013; sigma=.004
        y=20+100*np.exp(-.5*((x-center)/sigma)**2)
        r=sp.centroid(x,y,centroided=False,snr_min=3,noise_sigma=1,baseline=20)
        p=r["peaks"][0]
        self.assertAlmostEqual(p["mz"],center,places=6)
        self.assertAlmostEqual(p["height"],100,delta=.01)
        self.assertAlmostEqual(p["fwhm"],2*np.sqrt(2*np.log(2))*sigma,delta=2e-5)
        self.assertAlmostEqual(p["resolving_power"],center/(2*np.sqrt(2*np.log(2))*sigma),delta=20)
        a=sp.centroid(x,y,centroided=False,snr_min=3,noise_sigma=1,baseline=20,intensity_mode="area")["peaks"][0]
        self.assertAlmostEqual(a["intensity"],100*sigma*np.sqrt(2*np.pi),places=6)
        self.assertAlmostEqual(a["snr"],100,delta=.01)

    def test_noise_fixed_seed_and_profile_peak_recovery(self):
        rng=np.random.default_rng(4729)
        x=np.linspace(100,110,10001)
        y=30+rng.normal(0,2,len(x))
        for center,height in ((102.0013,100),(106.0002,60)):
            y+=height*np.exp(-.5*((x-center)/.01)**2)
        noise=sp.estimate_noise(y,False)
        self.assertAlmostEqual(noise["sigma"],2,delta=.1)
        r=sp.centroid(x,y,centroided=False,snr_min=10,baseline=30)
        self.assertEqual(len(r["peaks"]),2)
        for center in (102.0013,106.0002):
            self.assertLess(min(abs(p["mz"]-center) for p in r["peaks"]),.003)

    def test_zero_noise_explicit_gate(self):
        with self.assertRaisesRegex(ValueError,"噪声为零"):
            sp.centroid([100,101],[10,10],centroided=True,snr_min=3)
        r=sp.centroid([100,101],[10,10],centroided=True,snr_min=0)
        self.assertIsNone(r["peaks"][0]["snr"])

    def cluster(self, x, **kwargs):
        p=[{"mz":a,"intensity":v} for a,v in zip(x,np.arange(len(x),0,-1)*100)]
        return sp.isotope_clusters(p,max_charge=kwargs.pop("max_charge",6),tolerance_ppm=3,
            tolerance_da=.0001,min_peaks=2,max_missing=1,polarity=kwargs.pop("polarity",1),**kwargs)

    def test_isotope_charges_missing_mono_and_overlaps(self):
        delta=1.0033548
        x=sorted([200+k*delta/2 for k in range(3)]+[300+k*delta/3 for k in range(3)])
        r=self.cluster(x)
        self.assertTrue(any(c["charge"]==2 and len(c["peak_indices"])==3 for c in r["clusters"]))
        self.assertTrue(any(c["charge"]==3 and len(c["peak_indices"])==3 for c in r["clusters"]))
        for c in r["clusters"]:
            self.assertTrue(c["ambiguous"])
            self.assertEqual([h["missing_leading"] for h in c["monoisotopic_candidates"]],[0,1])
        self.assertTrue(any(len(p["cluster_ids"])>1 for p in r["peaks"]))
        missing=self.cluster([400+delta,400+2*delta,400+3*delta],max_charge=1,polarity=-1)
        c=missing["clusters"][0]
        self.assertEqual(c["charge"],-1)
        self.assertAlmostEqual(c["monoisotopic_candidates"][1]["monoisotopic_mz"],400)

    def test_internal_gap_averagine_and_tolerance_rejection(self):
        r=self.cluster([200,201.0033548,203.0100644],max_charge=1,mode="averagine")
        self.assertEqual(r["clusters"][0]["isotope_orders_from_first"],[0,1,3])
        self.assertIn("score",r["clusters"][0]["monoisotopic_candidates"][0])
        self.assertEqual(self.cluster([200,201.1],max_charge=1)["clusters"],[])

    def test_esi_neutral_mass_positive_negative_and_non_ladder(self):
        rng=np.random.default_rng(51)
        for polarity in (-1,1):
            charges=np.arange(8,15)
            mass=12345.6789
            x=mass/charges+polarity*1.0072764665789
            x=x*(1+rng.normal(0,.1e-6,len(x)))
            peaks=[{"mz":float(a),"intensity":float(b)} for a,b in zip(x,np.arange(10,17)*100)]
            result=sp.deconvolve(peaks,polarity=polarity,max_charge=30,min_charge_states=3,tolerance_ppm=2,tolerance_da=.001)
            best=result["candidates"][0]
            self.assertAlmostEqual(best["neutral_mass"],mass,delta=.005)
            self.assertEqual({abs(s["charge"]) for s in best["charge_states"]},set(charges))
            self.assertLess(best["spread_ppm"],1)
            self.assertEqual(len(best["charge_states"]),7)
        sparse=[{"mz":mass/z+sp.PROTON_MASS,"intensity":100} for z in (4,7,10)]
        result=sp.deconvolve(sparse,polarity=1,max_charge=10,min_charge_states=3,tolerance_ppm=1,tolerance_da=.0001)
        self.assertFalse(any(abs(c["neutral_mass"]-mass)<.01 for c in result["candidates"]))

    def test_recalibration_linear_quadratic_and_refusal(self):
        observed=np.array([100.,300,500,700,900])
        for degree,delta in ((1,.003+2e-6*observed),(2,.003+2e-6*observed+1e-8*observed**2)):
            reference=observed-delta
            calibrants=[{"observed_mz":a,"reference_mz":b} for a,b in zip(observed,reference)]
            result=sp.recalibrate(observed,np.ones(5),calibrants=calibrants,degree=degree)
            np.testing.assert_allclose(result["mz"],reference,atol=1e-10)
            self.assertLess(result["rms_after_ppm"],1e-8)
            self.assertGreater(result["rms_before_ppm"],1)
            heldout=np.array([250.,650.])
            correction=.003+2e-6*heldout+(1e-8*heldout**2 if degree==2 else 0)
            check=sp.recalibrate(heldout,[1,1],calibrants=calibrants,degree=degree)
            np.testing.assert_allclose(check["mz"],heldout-correction,atol=1e-10)
            with self.assertRaisesRegex(ValueError,"至少"):
                sp.recalibrate(observed,np.ones(5),calibrants=calibrants[:degree],degree=degree)
        with self.assertRaisesRegex(ValueError,"互异"):
            sp.recalibrate(observed,np.ones(5),calibrants=[calibrants[0]]*3,degree=2)

    def test_scan_sum_average_and_normalization(self):
        scans=store.validate_scans({"rt_min":[1,2,3],"ms_level":[1]*3,"polarity":[1]*3,
            "centroided":[True]*3,"offsets":[0,2,4,6],"mz":[100,200,100.0001,200,100,200],
            "intensity":[10,20,30,40,50,60]})
        for aggregation, expected in (("sum",[40,60]),("mean",[20,30])):
            result=sp.combine_scans(scans,rt_window=[1,2],aggregation=aggregation,mz_bin_da=.001)
            np.testing.assert_allclose(result["intensity"],expected)
            self.assertAlmostEqual(result["mz"][0],100.000075)
        np.testing.assert_allclose(sp.normalize([20,40],"base_peak"),[50,100])
        np.testing.assert_allclose(sp.normalize([20,40],"tic"),[100/3,200/3])
        scans["polarity"][1]=-1
        with self.assertRaisesRegex(ValueError,"混合"):
            sp.combine_scans(scans,rt_window=[1,3],aggregation="sum",mz_bin_da=.001)

    def test_profile_sum_requires_identical_grids(self):
        s=store.validate_scans({"rt_min":[1,2],"ms_level":[1,1],"polarity":[1,1],
            "centroided":[False,False],"offsets":[0,3,6],"mz":[100,101,102]*2,
            "intensity":[1,5,1,2,10,2]})
        r=sp.combine_scans(s,rt_window=[1,2],aggregation="sum",mz_bin_da=.001)
        self.assertFalse(r["centroided"])
        np.testing.assert_array_equal(r["intensity"],[3,15,3])
        s["mz"][3]+=.0001
        with self.assertRaisesRegex(ValueError,"网格不同"):
            sp.combine_scans(s,rt_window=[1,2],aggregation="sum",mz_bin_da=.001)

    def test_mass_axis_validation(self):
        for x,y in (([0,100],[1,1]),([100,100],[1,1]),([100,101],[-1,2]),([100,np.nan],[1,2])):
            with self.subTest(x=x,y=y), self.assertRaises(ValueError):
                sp.centroid(x,y,centroided=True,snr_min=0)


class RouteTests(unittest.TestCase):
    def call(self,name,body):
        result=ms.dispatch("hrms/"+name,body,{})
        json.dumps(result,allow_nan=False)
        self.assertIn("summary",result)
        for key in ("template","parameters","engine_version","counts","warnings","timings"):
            self.assertIn(key,result["summary"])
        return result

    def test_validate_and_all_inline_processing_routes(self):
        body={"mz":[100,101.0033548,102.0067096],"intensity":[100,50,25],"centroided":True,"polarity":1,
              "parameters":{"noise_sigma":1}}
        result=self.call("validate",body)
        self.assertTrue(result["valid"])
        self.assertEqual(result["mz_range"],[100,102.0067096])
        self.assertIsNone(result["resolving_power_estimate"])
        self.assertEqual(self.call("spectrum",body)["scan_count"],1)
        self.assertEqual(len(self.call("centroid",body)["peaks"]),3)
        result=self.call("peaks",body)
        self.assertEqual(result["peak_list_schema"],"hrms-peaks/1")
        self.assertEqual(len(result["peaks"]),3)
        self.assertIn("cluster_ids",result["peaks"][0])
        bad={**body,"polarity":0}
        self.assertFalse(self.call("validate",bad)["valid"])
        with self.assertRaisesRegex(ValueError,"polarity"):
            self.call("peaks",bad)

    def test_centroid_gate_template_validation_and_deconv_route(self):
        body={"mz":[100,101,102],"intensity":[1,10,1],"centroided":False,
              "parameters":{"noise_sigma":1,"centroid_policy":"require"}}
        with self.assertRaisesRegex(ValueError,"需要质心谱"):
            self.call("peaks",body)
        self.assertFalse(self.call("validate",body)["valid"])
        with self.assertRaisesRegex(ValueError,"未知 HRMS"):
            self.call("spectrum",{**body,"template":"typo"})
        with self.assertRaisesRegex(ValueError,"不支持参数"):
            self.call("spectrum",{**body,"parameters":{"typo":1}})
        mass=10000.
        b={"mz":[mass/z+sp.PROTON_MASS for z in range(10,15)],"intensity":[100]*5,"centroided":True,
           "polarity":1,"parameters":{"noise_sigma":1,"max_charge":30}}
        result=self.call("deconvolve",b)
        self.assertAlmostEqual(result["candidates"][0]["neutral_mass"],mass)
        self.assertEqual(result["summary"]["template"],"hrms-intact-deconv")

    def test_parameter_errors_are_explicit(self):
        body={"mz":[100,101],"intensity":[1,2],"centroided":True}
        for p in ({"snr_min":-1},{"max_charge":1.5},{"mz_bin_da":0},{"aggregation":"invalid"},
                  {"snr_min":None},{"max_charge":None}):
            with self.subTest(parameters=p), self.assertRaises(ValueError):
                self.call("validate",{**body,"parameters":p})
        with self.assertRaisesRegex(ValueError,"calibrants"):
            self.call("validate",{**body,"template":"hrms-recalibrate","parameters":{"calibrants":None}})
        preflight=self.call("validate",{**body,"polarity":1})
        self.assertFalse(preflight["valid"])
        self.assertTrue(any("噪声为零" in message for message in preflight["blocking_errors"]))

    def test_recalibrate_route_and_cache_window(self):
        b={"mz":[100,200],"intensity":[10,20],"centroided":True,
           "parameters":{"calibrants":[{"observed_mz":100,"reference_mz":99.99},{"observed_mz":200,"reference_mz":199.99}]}}
        np.testing.assert_allclose(self.call("recalibrate",b)["mz"],[99.99,199.99])
        with tempfile.TemporaryDirectory(prefix="hrms-route-") as root:
            d=instruments.read(mzml_bytes([100,101],[10,20],count=2),"cache.mzML")
            store.capture(d,root)
            digest=d["source"]["sha256"]
            ctx={"data_dir":Path(root)}
            result=ms.dispatch("hrms/spectrum",{"sha256":digest,"scan_index":1},ctx)
            self.assertEqual(result["polarity"],-1)
            result=ms.dispatch("hrms/spectrum",{"sha256":digest,"rt_window":[1,2],"parameters":{"ms_level":1}},ctx)
            self.assertEqual(result["scan_count"],1)
            self.assertEqual(result["scan_indices"],[0])
            self.assertEqual(result["source"]["scan_indices"], [0])
            self.assertEqual(result["source"]["rt_window"], [1., 2.])
            self.assertEqual(result["source"]["rt_min"], 1.)
            self.assertEqual(result["source"]["request"]["parameters"]["ms_level"], 1)
            self.assertIsNone(result["source"]["request"]["parameters"]["polarity"])

    def test_every_route_has_replayable_inline_source(self):
        body = {"mz": [100, 101.0033548, 102.0067096], "intensity": [100, 50, 25],
            "centroided": True, "polarity": 1, "ms_level": 1,
            "ignored_output": "must not enter replay"}
        for name in ("validate", "spectrum", "centroid", "peaks", "deconvolve", "recalibrate"):
            parameters = {"calibrants": [{"observed_mz": 100, "reference_mz": 100},
                {"observed_mz": 102, "reference_mz": 102}]} if name == "recalibrate" else {"snr_min": 0}
            with self.subTest(route=name):
                result = self.call(name, {**body, "parameters": parameters})
                source = result["source"]
                self.assertEqual(source["kind"], "inline")
                self.assertNotIn("sha256", source)
                self.assertEqual(source["scan_indices"], [])
                self.assertIsNone(source["rt_window"])
                self.assertIsNone(source["rt_min"])
                self.assertEqual(set(source["request"]),
                    {"mz", "intensity", "centroided", "polarity", "ms_level", "template", "parameters"})
                replay = self.call(name, source["request"])
                self.assertEqual(replay["source"], source)
                for key in ("mz", "intensity", "peaks", "clusters", "candidates", "valid", "residuals"):
                    if key in result:
                        self.assertEqual(replay[key], result[key])

    def test_committed_fixtures_every_route_preserves_cache_source_and_selection(self):
        with tempfile.TemporaryDirectory(prefix="hrms-source-") as root:
            ctx = {"data_dir": root}
            for name in ("hrms_pyteomics_test.mgf", "hrms_pyteomics_test.mzML"):
                data = instruments.read((FIXTURES/name).read_bytes(), name)
                store.capture(data, root)
                sha = data["source"]["sha256"]
                scans = store.load(root, sha)
                # The mzML fixture's two profile grids differ: select one RT, without interpolation.
                last_rt = float(scans["rt_min"][-1])
                window = [float(scans["rt_min"][0]), last_rt] if name.endswith(".mgf") else [last_rt, last_rt]
                for selection in ({}, {"scan_index": 1}, {"rt_window": window}):
                    indices = [i for i, rt in enumerate(scans["rt_min"]) if window[0] <= rt <= window[1]] if "rt_window" in selection else [selection.get("scan_index", 0)]
                    for operation in ("validate", "spectrum", "centroid", "peaks", "deconvolve", "recalibrate"):
                        parameters = {"calibrants": [{"observed_mz": 100, "reference_mz": 100},
                            {"observed_mz": 200, "reference_mz": 200}]} if operation == "recalibrate" else {"snr_min": 0, "max_charge": 3}
                        body = {"sha256": sha, **selection, "parameters": parameters,
                            "scan_indices": [999], "rt_min": 999, "summary": {"not": "an input"}}
                        with self.subTest(fixture=name, selection=selection, operation=operation):
                            result = ms.dispatch("hrms/"+operation, body, ctx)
                            source = result["source"]
                            json.dumps(source, allow_nan=False)
                            self.assertEqual(source["kind"], "cache")
                            self.assertEqual(source["sha256"], sha)
                            self.assertEqual(source["scan_indices"], indices)
                            self.assertEqual(source["rt_window"], selection.get("rt_window"))
                            self.assertEqual(source["rt_min"], float(scans["rt_min"][indices[0]]) if len(indices) == 1 else None)
                            self.assertEqual(set(source["request"]), {"sha256", "template", "parameters",
                                "rt_window" if "rt_window" in selection else "scan_index"})
                            self.assertEqual(set(source["request"]["parameters"]), set(TEMPLATES[result["summary"]["template"]]))
                            replay = ms.dispatch("hrms/"+operation, source["request"], ctx)
                            self.assertEqual(replay["source"], source)
                            for key in ("mz", "intensity", "peaks", "clusters", "candidates", "valid", "residuals"):
                                if key in result:
                                    self.assertEqual(replay[key], result[key])


if __name__ == "__main__":
    unittest.main()
