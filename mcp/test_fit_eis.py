"""Equivalent-circuit EIS engine tests (mcp/py/fitting/eis.py)."""
import cmath
import json
import math
import sys
import unittest
from pathlib import Path

import numpy as np

MCP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(MCP_DIR / "py"))

import instruments
from fitting import eis

FIXTURES = MCP_DIR / "fixtures" / "instruments"
TWO_PI = 2 * math.pi


def f_of(w):
    return np.array([w / TWO_PI])


class ParserTests(unittest.TestCase):
    def test_parse(self):
        p = eis.parse_circuit("R0-p(R1,CPE1)-Wo2-p(R3-Ws4,C5)-L6-W7")
        self.assertEqual(p["param_names"], ["R0", "R1", "CPE1_Q", "CPE1_n", "Wo2_R", "Wo2_tau",
                                            "R3", "Ws4_R", "Ws4_tau", "C5", "L6", "W7"])
        for bad in ["R0-", "p(R1)", "R0-R0", "X1", "p(R1,C1", "R0)", "Rx"]:
            with self.assertRaises(ValueError, msg=bad):
                eis.parse_circuit(bad)

    def test_series_parallel_combination(self):
        f = np.array([10.0, 1000.0])
        z = eis.impedance("R0-p(R1,C1)", {"R0": 5, "R1": 100, "C1": 1e-5}, f)
        w = TWO_PI * f
        np.testing.assert_allclose(z, 5 + 100 / (1 + 1j * w * 100 * 1e-5), rtol=1e-12)


class ElementTests(unittest.TestCase):
    def check(self, circuit, params, w, expected):
        z = eis.impedance(circuit, params, f_of(w))[0]
        self.assertAlmostEqual(z.real, expected.real, places=9, msg=(circuit, w))
        self.assertAlmostEqual(z.imag, expected.imag, places=9, msg=(circuit, w))

    def test_hand_values(self):
        s2 = math.sqrt(0.5)
        self.check("R0", [10], 1.0, 10 + 0j)
        self.check("R0", [10], 1e5, 10 + 0j)
        self.check("C0", [1e-3], 1.0, -1000j)
        self.check("C0", [1e-3], 1000.0, -1j)
        self.check("L0", [1e-3], 1000.0, 1j)
        self.check("L0", [1e-3], 1.0, 1e-3j)
        self.check("CPE0", [1, 0.5], 1.0, complex(s2, -s2))
        self.check("CPE0", [1, 0.5], 4.0, complex(s2 / 2, -s2 / 2))
        self.check("CPE0", [1e-3, 1.0], 1000.0, -1j)  # n=1 -> capacitor
        self.check("W0", [2], 4.0, 1 - 1j)
        self.check("W0", [2], 1.0, 2 - 2j)
        # coth(z)/z and tanh(z)/z, z = sqrt(j w tau), evaluated independently with cmath
        self.check("Wo0", [1, 1], 1.0, complex(0.3312380919845214, -1.0220127244259882))
        self.check("Wo0", [1, 1], 10.0, complex(0.2272742220012838, -0.21740566512922344))
        self.check("Ws0", [1, 1], 1.0, complex(0.8854508122591166, -0.28697787276922904))
        self.check("Ws0", [2, 0.1], 100.0, 2 * complex(0.21978195817412055, -0.22975838060269396))
        z = cmath.sqrt(1j * 3.0 * 0.5)
        self.check("Wo0", [4, 0.5], 3.0, 4 * cmath.cosh(z) / cmath.sinh(z) / z)

    def test_limits(self):
        # Ws -> R at low frequency; Wo,Ws -> R/sqrt(j w tau) at high frequency (no overflow)
        self.assertAlmostEqual(eis.impedance("Ws0", [7, 1], f_of(1e-8))[0].real, 7, places=6)
        w = 1e9
        for el in ("Wo0", "Ws0"):
            z = eis.impedance(el, [7, 1], f_of(w))[0]
            ref = 7 / cmath.sqrt(1j * w)
            self.assertTrue(abs(z - ref) < 1e-9 * abs(ref) + 1e-12, el)


class FitTests(unittest.TestCase):
    def test_synthetic_randles(self):
        circuit = "R0-p(R1,CPE1)-W1"
        true = [20.0, 100.0, 1e-5, 0.85, 50.0]
        f = np.logspace(5, -2, 71)
        z = eis.impedance(circuit, true, f)
        rng = np.random.default_rng(0)
        noise = 0.005 * np.abs(z) * (rng.standard_normal(f.size) + 1j * rng.standard_normal(f.size))
        res = eis.fit_circuit(f, z + noise, circuit, [30.0, 60.0, 3e-5, 0.7, 30.0])
        json.dumps(res)
        self.assertTrue(res["convergence"]["success"])
        for name, value in zip(res["param_names"], true):
            self.assertAlmostEqual(res["params"][name] / value, 1.0, delta=0.02, msg=name)
            self.assertLess(abs(res["params"][name] - value), 5 * res["std_errors"][name], msg=name)
        self.assertEqual(len(res["residuals"]["real_rel"]), f.size)
        self.assertLess(max(map(abs, res["residuals"]["imag_rel"])), 0.03)
        for weighting in ("unit", "proportional"):
            r = eis.fit_circuit(f, z, circuit, [30.0, 60.0, 3e-5, 0.7, 30.0], weighting=weighting)
            for name, value in zip(r["param_names"], true):
                self.assertAlmostEqual(r["params"][name] / value, 1.0, delta=1e-4, msg=(weighting, name))

    def test_bounds_validation(self):
        with self.assertRaises(ValueError):
            eis.fit_circuit([1, 2, 3], [1, 2, 3], "R0-CPE1", [1, 1.0, 1.5])  # n > 1

    def assert_matches(self, res, ref_p, ref_std, tol_p, tol_std):
        for name, p, s in zip(res["param_names"], ref_p, ref_std):
            self.assertAlmostEqual(res["params"][name] / p, 1.0, delta=tol_p, msg=name)
            self.assertAlmostEqual(res["std_errors"][name] / s, 1.0, delta=tol_std, msg=name)

    def test_biologic_vs_impedance_py(self):
        ds = instruments.read((FIXTURES / "biologic_7245929.mpt").read_bytes(), "biologic_7245929.mpt")
        rows = np.array([r[:3] for r in ds["blocks"][0]["rows"]])
        # columns freq/Hz, Re(Z)/Ohm, -Im(Z)/Ohm -> Z = Re - j(-Im). Points above 100 kHz
        # (negative Re(Z), lead artefacts) are excluded: 35 of 43 points remain.
        keep = rows[:, 0] <= 1e5
        f, z = rows[keep, 0], rows[keep, 1] - 1j * rows[keep, 2]
        self.assertEqual(keep.sum(), 35)
        res = eis.fit_circuit(f, z, "R0-p(R1,CPE1)-CPE2", [18, 20, 1e-4, 0.8, 1e-2, 0.8])
        # impedance.py 1.7.1 CustomCircuit(...).fit(f, Z, weight_by_modulus=True): parameters_, conf_
        ref_p = [18.07186238351338, 21.329611139041003, 0.0017159731081634615,
                 0.5948343694268726, 0.0019146804325578116, 0.9772243023098615]
        ref_std = [0.10863338223800441, 1.2134296379908245, 0.0002333336389415956,
                   0.019574748212554265, 4.419730478553778e-05, 0.011763895861959384]
        self.assert_matches(res, ref_p, ref_std, 1e-5, 1e-3)

    def test_gamry_vs_impedance_py(self):
        ds = instruments.read((FIXTURES / "gamry_7245929.DTA").read_bytes(), "gamry_7245929.DTA")
        cols = [c["name"] for c in ds["blocks"][0]["columns"]]
        i_f, i_re, i_im = cols.index("Freq"), cols.index("Zreal"), cols.index("Zimag")
        rows = np.array([[r[i_f], r[i_re], r[i_im]] for r in ds["blocks"][0]["rows"]])
        # Gamry Zimag is the physical Z'' (negative = capacitive): Z = Zreal + j Zimag.
        keep = rows[:, 0] <= 5000
        f, z = rows[keep, 0], rows[keep, 1] + 1j * rows[keep, 2]
        res = eis.fit_circuit(f, z, "R0-p(R1,CPE1)-W1", [20, 1000, 1e-4, 0.9, 10])
        ref_p = [19.761932092550886, 51915.42258409208, 0.0013556309383623353,
                 0.9999999999999999, 30.554453710978102]
        ref_std = [0.08744826661530322, 33298.55200067319, 7.551309006974642e-06,
                   0.004991808421660795, 1.8091779404981807]
        # R1 is weakly determined (blocking-like data, std ~64 %), hence the looser tolerance.
        self.assert_matches(res, ref_p, ref_std, 1e-4, 1e-3)
        self.assertIn("CPE1_n", res["convergence"]["active_bounds"])


if __name__ == "__main__":
    unittest.main()
