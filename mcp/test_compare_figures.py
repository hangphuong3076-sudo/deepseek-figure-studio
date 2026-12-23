"""Offline checks of scheduling and acceptance, without launching either renderer."""

from contextlib import redirect_stdout
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import compare_figures as bench
from figure_gallery import write_gallery


class ComparisonTests(unittest.TestCase):
    def test_original_settings_require_matching_fields_and_units(self):
        fields = {"laser_wavelength": dict(value=532, unit="nm"),
                  "acquisition_time": dict(value=10, unit="s"),
                  "accumulation_count": dict(value=3, unit="1")}
        bench.check_original_acquisition({"acquisition": fields})
        for key, wrong in [("accumulation_count", None), ("acquisition_time", dict(value=110, unit="s")),
                           ("laser_wavelength", dict(value=532, unit="um"))]:
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                bench.check_original_acquisition({"headers": ["Sample 3, laser 532 nm, exposure 110 s"],
                                                  "acquisition": {**fields, key: wrong}})

    def simulate(self, *options, unstable=""):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        calls, ticks = [], []

        def worker(cmd, **kwargs):
            out = Path(cmd[-1])
            arm = out.name
            calls.append(arm)
            trial = int(out.parent.name[-2:]) if out.parent.name.startswith("repeat-") else 1
            ticks.append({"A": [1, 2, 6], "B": [4, 3, 5]}[arm][trial - 1])
            for ext in ("svg", "pdf", "png"):
                changed = arm in unstable and trial == 2 and ext == "pdf"
                (out / f"figure.{ext}").write_bytes(b"changed" if changed else b"stable")
            return bench.subprocess.CompletedProcess(cmd, 0)

        def comparison(path, case, *args):
            metrics = (
                dict(D=1352, G=1594, raw_ratio=0.81, corrected_ratio=0.78,
                     baseline={"windows": [[1000, 1200], [1700, 1900]]})
                if case == "her_raman"
                else dict(tm={"A": 50, "B": 51}, order=["B", "A"], delta_tm=1, n={"A": 3, "B": 3})
            )
            return dict(metrics=metrics, points=2, bars=0, original_check=False)

        with (
            patch.object(sys, "argv", ["bench", "--output", str(root), *options]),
            patch.object(bench.subprocess, "run", side_effect=worker),
            patch.object(bench.time, "perf_counter", side_effect=lambda: ticks.pop() if ticks else 0),
            patch.object(bench, "artifacts", return_value={"px": [20, 10]}),
            patch.object(bench, "compare", side_effect=comparison),
            redirect_stdout(io.StringIO()),
        ):
            status = bench.main()
        run = next(root.iterdir())
        self.run_dir = run
        return status, "".join(calls), bench.load(run / "summary.json"), (run / "index.html").read_text(encoding="utf8")

    def test_gallery_verifies_originals_and_limits_embedded_data(self):
        status, _, summary, report = self.simulate("--gallery")
        self.assertEqual(status, 0)
        self.assertIn('href="gallery.html"', report)
        gallery = self.run_dir / "gallery.html"
        html = gallery.read_text(encoding="utf8")
        self.assertEqual(html.count(' download="'), 12)
        self.assertIn("合成示例", html)
        self.assertIn("3 轮输出逐字节一致", html)
        self.assertIn("0.7800", html)
        self.assertIn("+1.00", html)
        row = summary["cases"]["kinetics_dsf"]
        row["warnings"] = ['<script>replace()</script>']
        row["metrics"]["headers"] = ["private_header_must_not_leak"]
        write_gallery(self.run_dir, summary)
        html = gallery.read_text(encoding="utf8")
        self.assertIn("&lt;script&gt;replace()", html)
        self.assertNotIn("<script>replace()", html)
        self.assertNotIn("private_header_must_not_leak", html)
        (self.run_dir / "her_raman/A/figure.svg").write_bytes(b"edited")
        with self.assertRaisesRegex(ValueError, "图件已改变"):
            write_gallery(self.run_dir, summary)

    def test_gallery_requires_success_and_handles_single_run(self):
        self.simulate("--case", "kinetics_dsf", "--gallery", "--repeat", "1")
        html = (self.run_dir / "gallery.html").read_text(encoding="utf8")
        self.assertIn("仅运行一轮", html)
        self.assertNotIn("逐字节一致", html)
        self.assertNotIn("her_raman", html)
        self.simulate("--case", "her_raman", "--gallery", unstable="B")
        self.assertFalse((self.run_dir / "gallery.html").exists())

    def test_alternation_and_timing(self):
        status, calls, summary, report = self.simulate()
        self.assertEqual(status, 0)
        self.assertEqual(calls, "ABBAABBAABBA")
        self.assertEqual(summary["repeat"], 3)
        first, second = summary["cases"].values()
        self.assertEqual(first["execution_order"], ["AB", "BA", "AB"])
        self.assertEqual(second["execution_order"], ["BA", "AB", "BA"])
        self.assertEqual(first["A"]["seconds"], 2)
        self.assertEqual(first["A"]["seconds_distribution"], dict(min=1, p90=5.2, max=6))
        self.assertEqual(first["B"]["seconds_distribution"]["p90"], 4.8)
        self.assertIn("AB / BA / AB", report)
        self.assertIn("P90", report)

    def test_each_arm_must_be_reproducible(self):
        for unstable in ("A", "B", "AB"):
            with self.subTest(unstable=unstable):
                status, _, summary, report = self.simulate("--case", "her_raman", unstable=unstable)
                self.assertEqual(status, 1)
                row = summary["cases"]["her_raman"]
                self.assertFalse(row["ok"])
                for arm in "AB":
                    self.assertEqual(row[arm]["identical"]["pdf"], arm not in unstable)
                    if arm in unstable:
                        self.assertIn(f"{arm} 组 PDF", row["error"])
                self.assertIn("第 2 轮", report)
                self.assertNotIn("第 3 轮", report)

    def test_single_round_does_not_claim_reproducibility(self):
        status, calls, summary, report = self.simulate("--case", "kinetics_dsf", "--repeat", "1")
        self.assertEqual((status, calls), (0, "AB"))
        for arm in "AB":
            self.assertEqual(summary["cases"]["kinetics_dsf"][arm]["identical"], {})
        self.assertNotIn("P90", report)
        self.assertNotIn("均逐字节一致", report)
