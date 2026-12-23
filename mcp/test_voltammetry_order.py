"""Instrument methods are declared by the file, not by its filename or scan shape."""

import sys
import unittest
from pathlib import Path

MCP = Path(__file__).resolve().parent
sys.path.insert(0, str(MCP / "py"))
import instruments

FIXTURES = MCP / "fixtures" / "instruments"


class VoltammetryOrderTests(unittest.TestCase):
    def read(self, raw, filename, technique, *, ordered=True):
        top = instruments.detect(filename, raw[:65536], len(raw))[0]
        dataset = instruments.read(raw, filename)
        self.assertEqual((top["technique"], dataset["technique"]), (technique, technique))
        summary = instruments.summarize(dataset)
        source = instruments.to_table(dataset)["source_info"]
        for item in (summary, source):
            if ordered:
                self.assertEqual(item["line_order"], "input")
            else:
                self.assertNotIn("line_order", item)
            self.assertEqual(item["acquisition"], dataset["acquisition"])
        return dataset

    @unittest.skipUnless(FIXTURES.is_dir(), "本地 ZIP 未附带仪器原始测试文件")
    def test_chi_real_cv_cannot_be_relabelled_by_filename(self):
        raw = (FIXTURES / "chi_cv_ecat_mit.txt").read_bytes()
        result = self.read(raw, "LSV.txt", "cv")
        self.assertEqual(result["acquisition"]["technique_title"], "Cyclic Voltammetry")
        self.assertEqual(result["acquisition"]["technique_basis"], "instrument_title")
        lines = raw.decode("utf-8-sig").splitlines()
        start = next(i for i, line in enumerate(lines) if line.startswith("Potential/V"))
        source = [list(map(float, line.split(","))) for line in lines[start + 1 :] if line.strip()]
        self.assertEqual(len(source), 4400)
        self.assertEqual(instruments.to_table(result)["rows"], source)

    def test_chi_explicit_linear_sweep_header(self):
        raw = (
            b"Date\nLinear Sweep Voltammetry\nInstrument Model: CHI660D\n"
            b"Potential/V, Current/A\n0,1e-6\n-0.1,2e-6\n-0.2,3e-6\n"
        )
        result = self.read(raw, "cyclic_voltammetry.txt", "lsv")
        self.assertEqual(result["acquisition"]["technique_basis"], "instrument_title")
        self.assertEqual(result["acquisition"]["technique_title"], "Linear Sweep Voltammetry")
        self.assertNotIn("tpl-cv", instruments.summarize(result)["technique_info"]["templates"])
        unknown = raw.replace(b"Linear Sweep Voltammetry", b"Unknown")
        self.assertFalse(instruments.detect("lsv.txt", unknown, len(unknown)))

    @unittest.skipUnless(FIXTURES.is_dir(), "本地 ZIP 未附带仪器原始测试文件")
    def test_nova_real_sweep_renamed_and_reversed(self):
        raw = (FIXTURES / "autolab_nova_ascii_theher_lsv.txt").read_bytes()
        header, *records = raw.splitlines()
        rows = [list(map(float, line.split(b"\t"))) for line in records if line.strip()]
        self.assertEqual(len(rows), 185)
        for filename in ("lsv.txt", "cyclic_voltammetry.txt", "unknown.txt"):
            for reverse in (False, True):
                with self.subTest(filename=filename, reverse=reverse):
                    data = b"\n".join([header, *reversed(records)]) if reverse else raw
                    ds = self.read(data, filename, "voltammetry")
                    self.assertEqual(
                        ds["acquisition"]["technique_basis"], "potential_current_columns"
                    )
                    self.assertFalse(ds["acquisition"]["potential_reversal"])
                    self.assertTrue(any("核对采集记录" in w for w in ds["warnings"]))
                    self.assertEqual(
                        instruments.to_table(ds)["rows"], rows[::-1] if reverse else rows
                    )

    def test_nova_direction_change_and_repeated_potentials_are_not_proof(self):
        raw = b"WE(1).Potential (mV);WE(1).Current (mA)\n" b"2;10\n1;11\n1;12\n2;13\n"
        ds = self.read(raw, "cv.txt", "voltammetry")
        info = instruments.summarize(ds)["technique_info"]
        self.assertEqual(info["labels"]["en"], ["Potential (mV)", "Current (mA)"])
        self.assertNotIn("tpl-cv", info["templates"])
        self.assertTrue(ds["acquisition"]["potential_reversal"])
        self.assertEqual(instruments.to_table(ds)["rows"], [[2, 10], [1, 11], [1, 12], [2, 13]])

    def test_reused_scan_id_does_not_regroup_rows(self):
        raw = (
            b"Potential applied (V);WE(1).Current (A);Scan\n"
            b"0;1;1\n1;2;1\n0;3;2\n1;4;2\n0;5;1\n1;6;1\n"
        )
        ds = self.read(raw, "series.csv", "voltammetry")
        self.assertEqual(len(ds["blocks"]), 3)
        self.assertEqual(len({b["label"] for b in ds["blocks"]}), 3)
        self.assertEqual([row[2] for row in instruments.to_table(ds)["rows"]], list(range(1, 7)))
        wide = instruments.to_table(ds, layout="wide")
        self.assertEqual(wide["source_info"]["line_order"], "input")
        self.assertEqual(wide["rows"], [[0, 1, 3, 5], [1, 2, 4, 6]])

    @unittest.skipUnless(FIXTURES.is_dir(), "本地 ZIP 未附带仪器原始测试文件")
    def test_other_axes_do_not_inherit_scan_order(self):
        raw = (FIXTURES / "autolab_nova_ascii_fisicoquimica_eis.txt").read_bytes()
        self.read(raw, "cv.txt", "eis", ordered=False)
        time = b"WE(1).Current (A);Time (s)\n0.2;0\n0.1;1\n"
        self.read(time, "lsv.csv", "amperometric", ordered=False)


if __name__ == "__main__":
    unittest.main()
