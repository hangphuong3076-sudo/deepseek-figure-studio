"""BET / BJH engine tests (mcp/py/fitting/bet.py)."""
import json
import sys
import unittest
from pathlib import Path

import numpy as np

MCP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(MCP_DIR / "py"))

import instruments
from fitting import bet

MICROMERITICS = MCP_DIR.parent / "docs" / "optimization" / "instruments" / "fixtures" / "pygaps_Micromeritics_Sample_C.xls"


def bet_isotherm(x, n_m, C):
    return n_m * C * x / ((1 - x) * (1 - x + C * x))


class BetTests(unittest.TestCase):
    def test_synthetic_bet_recovery(self):
        x = np.linspace(0.005, 0.5, 60)
        res = bet.bet_surface_area(x, bet_isotherm(x, 5.0, 100.0), unit="mmol/g", adsorbate="N2")
        json.dumps(res)
        self.assertAlmostEqual(res["n_m"] / 5.0, 1.0, delta=0.005)
        self.assertAlmostEqual(res["C"] / 100.0, 1.0, delta=0.005)
        expected = 5.0e-3 * bet.N_A * 0.162e-18
        self.assertAlmostEqual(res["S_BET_m2_g"] / expected, 1.0, delta=0.005)
        self.assertTrue(res["all_criteria_pass"])
        self.assertLessEqual(res["p_range_used"][1], 0.35)
        # cm3/g STP input and Ar cross-section
        res2 = bet.bet_surface_area(x, bet_isotherm(x, 5.0, 100.0) * 22.414, unit="cm3/g STP", adsorbate="Ar")
        self.assertAlmostEqual(res2["S_BET_m2_g"] / (5.0e-3 * bet.N_A * 0.142e-18), 1.0, delta=0.005)

    def test_rouquerol_type_one(self):
        x = np.concatenate([np.logspace(-5, -1, 40), np.linspace(0.12, 0.9, 20)])
        n = 10 * 5000 * x / (1 + 5000 * x) + 0.5 * bet_isotherm(x, 1.0, 20.0)
        res = bet.bet_surface_area(x, n, unit="mmol/g")
        self.assertTrue(res["all_criteria_pass"])
        self.assertTrue(all(c["pass"] for c in res["criteria"].values()))
        self.assertLess(res["p_range_used"][1], 0.05)
        self.assertGreaterEqual(res["p_range_used"][0], 0.0005)
        self.assertGreaterEqual(res["points_used"], 4)
        self.assertTrue(any("微孔" in w for w in res["warnings"]))
        # forcing the classical 0.05-0.3 range violates the criteria
        forced = bet.bet_surface_area(x, n, unit="mmol/g", p_range=(0.05, 0.3))
        self.assertFalse(forced["all_criteria_pass"])

    @unittest.skipUnless(MICROMERITICS.is_file(), "pyGAPS Micromeritics sample absent (ignored fixture)")
    def test_real_micromeritics_sample(self):
        ds = instruments.read(MICROMERITICS.read_bytes(), MICROMERITICS.name)
        rows = np.array(ds["blocks"][0]["rows"])
        res = bet.bet_surface_area(rows[:, 0], rows[:, 1], unit="cm3/g STP", adsorbate="N2")
        self.assertTrue(res["all_criteria_pass"])
        # The 3Flex report in the same file states "BET Surface Area: 594.9649 m²/g"
        # (range not stated).  Rouquerol range here: 0.00274-0.0291 -> 599.30 (+0.73 %).
        self.assertAlmostEqual(res["S_BET_m2_g"] / 594.9649, 1.0, delta=0.01)
        # pyGAPS 4.6.1 area_BET on the same points and range: 599.3036221476985 m²/g;
        # pyGAPS' own automatic range (0.00487-0.0291) gives 597.58 m²/g.
        same = bet.bet_surface_area(rows[:, 0], rows[:, 1], p_range=(0.00274, 0.0291))
        self.assertAlmostEqual(same["S_BET_m2_g"], 599.3036221476985, delta=1e-6)


class BjhTests(unittest.TestCase):
    def test_constants(self):
        self.assertAlmostEqual(float(bet.kelvin_radius_nm(np.exp(-1.0))), 0.9545, places=3)
        self.assertAlmostEqual(float(bet.harkins_jura_nm(0.5)), np.sqrt(13.99 / (0.034 + np.log10(2))) / 10)
        self.assertAlmostEqual(28.0134 / 22414 / 0.808, bet.N2_GAS_TO_LIQUID, places=6)

    def test_synthetic_cylinders(self):
        # Forward model under the BJH assumptions: cylinders of radius r are full while
        # r <= r_k + t, otherwise hold a film of thickness t.
        r = np.linspace(2.5, 20, 4000)
        w = np.exp(-0.5 * (np.log(r / 4.0) / 0.15) ** 2)
        vp = 0.5 * w / w.sum()
        p = np.concatenate([np.linspace(0.99, 0.5, 60), np.linspace(0.49, 0.35, 15)])
        rp = bet.kelvin_radius_nm(p) + bet.harkins_jura_nm(p)
        t = bet.harkins_jura_nm(p)
        v = [vp[r <= a].sum() + (vp[r > a] * (1 - (r[r > a] - b) ** 2 / r[r > a] ** 2)).sum()
             for a, b in zip(rp, t)]
        n = np.array(v) / bet.N2_GAS_TO_LIQUID
        res = bet.bjh_pore_distribution(p, n)
        json.dumps(res)
        self.assertAlmostEqual(res["total_pore_volume_cm3_g"], 0.5, places=9)
        self.assertAlmostEqual(res["bjh_cumulative_volume_cm3_g"] / 0.5, 1.0, delta=0.01)
        D = np.array(res["pore_diameter_nm"])
        mode = 2 * 4.0 * np.exp(-0.15 ** 2)  # mode of dV/dD for this population
        self.assertLess(abs(D[np.argmax(res["dV_dD_cm3_g_nm"])] - mode), 0.3)
        self.assertTrue(np.all(np.diff(D) > 0))

    @unittest.skipUnless(MICROMERITICS.is_file(), "pyGAPS Micromeritics sample absent (ignored fixture)")
    def test_real_sample_vs_pygaps(self):
        ds = instruments.read(MICROMERITICS.read_bytes(), MICROMERITICS.name)
        rows = np.array(ds["blocks"][0]["rows"])
        # pyGAPS 4.6.1 psd_mesoporous(psd_model='BJH', Harkins/Jura, Kelvin, hemispherical,
        # p_limits=(0.35, 0.995)) sum of pore_volumes; pyGAPS uses gamma=8.88e-3 N/m and
        # rho_l=0.8061 g/cm3 (vs 8.85e-3 and 0.808 here), so ~0.1-0.3 % differences are expected.
        ref = {"desorption": 0.013722850846587246, "adsorption": 0.01654382784613481}
        for branch, vol in ref.items():
            res = bet.bjh_pore_distribution(rows[:, 0], rows[:, 1], branch=branch)
            self.assertAlmostEqual(res["bjh_cumulative_volume_cm3_g"] / vol, 1.0, delta=0.005, msg=branch)
        top = int(np.argmax(rows[:, 0]))  # p/p0 = 0.98391 (Gurvich)
        self.assertAlmostEqual(res["total_pore_volume_cm3_g"], rows[top, 1] * 0.0015468, places=12)


if __name__ == "__main__":
    unittest.main()
