import os
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_schematic_mcp import MCP

sys.path.insert(0, str(Path(__file__).resolve().parent / "py"))


class MSToolTests(unittest.TestCase):
    def spectrum_cache(self):
        import numpy as np
        from ms import store
        sha = "e" * 64
        rt = np.linspace(0, 4, 81)
        masses = np.arange(40, 50) + .1
        signal = 10 + 1000 * np.exp(-((rt - 2) / .12) ** 2)
        store.capture({"source": {"sha256": sha}, "ms_scans": {
            "rt_min": rt, "ms_level": np.ones(len(rt)), "polarity": np.ones(len(rt)),
            "centroided": np.ones(len(rt)), "offsets": np.arange(len(rt) + 1) * len(masses),
            "mz": np.tile(masses, len(rt)),
            "intensity": (signal[:, None] * np.arange(1, 11)).ravel()}}, self.temp.name)
        return sha

    def test_current_spectrum_summary_retries_preserving_auto_and_explicit_bins(self):
        sha = self.spectrum_cache()
        doc = self.mcp.call("figure_create", {"width_mm": 160, "height_mm": 130})["doc"]
        for preparation in ({"query_mode": "auto"}, {"query_mode": "exact"},
                            {"query_mode": "auto", "spectrum_bin_da": .3},
                            {"query_mode": "exact", "spectrum_bin_da": 1}):
            with self.subTest(preparation=preparation):
                body = {"sha256": sha, "rt_min": 2, "confirmed": True,
                        "parameters": {**preparation, "max_points": 4}}
                source = self.mcp.call("figure_ms_analyze", {"route": "gcms/spectrum", "body": body})["result"]
                self.assertGreater(source["omitted_points"], 0)
                self.assertIn("query_mode_evidence", source["summary"]["parameters"])
                full = self.mcp.call("figure_ms_analyze", {"route": "gcms/spectrum", "body": {
                    **body, "parameters": {**preparation, "max_points": 10000}}})["result"]
                built = self.mcp.call("figure_ms_figure", {"doc": doc, "template_id": "tpl-ms-stick", "result": source})
                chart = built["doc"]["elements"][0]["chart"]
                self.assertEqual(chart["data"]["inline"]["rows"], full["query_peaks"])
                replay = chart["data"]["source_info"]["ms_summary"]["source_summary"]["parameters"]
                for key in ("query_mode", "query_mode_resolved", "spectrum_bin_da", "spectrum_bin_source", "noise_threshold"):
                    self.assertEqual(replay[key], full["summary"]["parameters"][key], key)

    def test_link_and_nested_source_warnings_are_returned_once(self):
        sha = self.spectrum_cache()
        linked = self.mcp.call("figure_ms_analyze", {"route": "link/gcms-library", "body": {
            "sha256": sha, "rt_min": 2, "confirmed": True,
            "library": {"text": "Name: DEMO candidate\nNum Peaks: 2\n40 10; 49 100\n"}}})["result"]
        self.assertNotIn("warnings", linked)
        expected = linked["summary"]["warnings"]
        self.assertTrue(expected)
        doc = self.mcp.call("figure_create", {"width_mm": 160, "height_mm": 130})["doc"]
        built = self.mcp.call("figure_ms_figure", {"doc": doc, "template_id": "tpl-ms-stick", "result": linked})
        self.assertEqual(built["warnings"], list(dict.fromkeys(expected)))
        trace = {"run_label": "A", "warnings": [expected[0]],
                 "summary": {"warnings": ["Nested trace warning", expected[0]]},
                 "chart": {"columns": ["rt_min", "raw"], "rows": [[0, 1], [1, 2]]}}
        built = self.mcp.call("figure_ms_figure", {"doc": doc, "template_id": "tpl-gcms-tic-overlay",
            "result": {"warnings": [expected[0]], "traces": [trace, {**trace, "run_label": "B"}]}})
        self.assertEqual(built["warnings"], [expected[0], "Nested trace warning"])

    def test_stick_accepts_pinned_labels_on_both_sides_and_validates_them(self):
        doc = self.mcp.call("figure_create", {"width_mm": 89, "height_mm": 170})["doc"]
        args = {"doc": doc, "template_id": "tpl-ms-stick", "result": {"query_peaks": [[39, 10], [40, 11], [94, 100], [300, .01]]},
                "parameters": {"top_n": 1, "mirror_query_peaks": [[39, 20], [94, 100]],
                               "peak_labels": [{"x": 300, "label": "Weak pinned ion"}, {"x": 39, "label": "Pinned reference", "down": True}]}}
        built = self.mcp.call("figure_ms_figure", args)
        svg = self.mcp.call("figure_render", {"doc": built["doc"], "format": "svg"})["svg"]
        self.assertIn("Weak pinned ion", svg)
        self.assertIn("Pinned reference", svg)
        for labels in ([{"x": 39, "label": "bad", "down": "yes"}], [{"x": True, "label": "bad"}],
                       [{"x": 300, "label": ""}], [{"x": 301, "label": "No actual peak"}]):
            self.assertFalse(self.mcp.call("figure_ms_figure", {**args, "parameters": {**args["parameters"], "peak_labels": labels}}, succeed=False)["ok"])

    def test_replicates_are_separate_and_mean_has_sample_sd_and_n_in_caption(self):
        runs=[{"run_label":name,"condition":300,"condition_unit":"°C","condition_label":"Temperature","peaks":[
            {"area":a,"category":"X"},{"area":b,"category":"Y"}]} for name,a,b in (("A",3,1),("B",1,3))]
        doc=self.mcp.call("figure_create",{"width_mm":183,"height_mm":155})["doc"]
        for mode in ("separate","mean"):
            result=self.mcp.call("figure_ms_analyze",{"route":"gcms/composition","body":{"runs":runs,"parameters":{"replicate_mode":mode}}})["result"]
            built=self.mcp.call("figure_ms_figure",{"doc":doc,"template_id":"tpl-gcms-class-composition","result":result})
            chart=next(e["chart"] for e in built["doc"]["elements"] if e["type"]=="chart")
            rows=chart["data"]["inline"]["rows"]
            self.assertEqual(len({r[0] for r in rows}),2 if mode=="separate" else 1)
            self.assertEqual(sum(r[1] for r in rows),200 if mode=="separate" else 100)
            svg=self.mcp.call("figure_render",{"doc":built["doc"],"format":"svg"})["svg"]
            self.assertIn("Temperature (°C)",svg)
            self.assertIn("Percent basis",svg)
            if mode=="mean":
                self.assertIn("n = 2",svg)
                self.assertIn("50.00 +/- 35.36",svg)

    def test_preview_refusal_explicit_preview_and_full_resolution_rerequest(self):
        import numpy as np
        from ms import store, dispatch
        sha="f"*64
        n=40
        store.capture({"source":{"sha256":sha},"ms_scans":{
            "rt_min":np.linspace(0,4,n),"ms_level":np.ones(n),"polarity":np.ones(n),
            "centroided":np.ones(n),"offsets":np.arange(n+1)*2,
            "mz":np.tile([43,94],n),"intensity":np.tile([10,20],n)}},self.temp.name)
        source=dispatch("gcms/chromatogram",{"sha256":sha,"confirmed":True,"parameters":{"max_points":4,"kind":"eic","ions":[43]}}, {"data_dir":self.temp.name})
        self.assertTrue(source["chart"]["decimated"])
        doc=self.mcp.call("figure_create",{"width_mm":183,"height_mm":145})["doc"]
        built=self.mcp.call("figure_ms_figure",{"doc":doc,"template_id":"tpl-gcms-tic-overlay","result":source})
        rows=built["doc"]["elements"][0]["chart"]["data"]["inline"]["rows"]
        self.assertEqual(len(rows),n)
        self.assertTrue(all(row[1]==10 for row in rows))
        self.assertTrue(any("max_points=10000" in w for w in built["warnings"]))
        for template,bad in (("tpl-gcms-tic-overlay",{"chart":{"columns":["rt_min","raw"],"rows":[[0,1],[1,2]],"decimated":True}}),
                             ("tpl-ms-stick",{"query_peaks":[[43,100]],"omitted_points":10}),
                             ("tpl-ms-stick",{"spectrum":{"query_peaks":[[43,100]],"omitted_points":10}})):
            self.assertFalse(self.mcp.call("figure_ms_figure",{"doc":doc,"template_id":template,"result":bad},succeed=False)["ok"])
            preview=self.mcp.call("figure_ms_figure",{"doc":doc,"template_id":template,"result":bad,"parameters":{"allow_preview":True}})
            svg=self.mcp.call("figure_render",{"doc":preview["doc"],"format":"svg"})["svg"]
            self.assertIn("PREVIEW",svg)
            self.assertTrue(preview["warnings"])
        flagged={"columns":["mz","I"],"rows":[[43,100]],"omitted_points":5}
        self.assertFalse(self.mcp.call("figure_ms_figure",{"doc":doc,"template_id":"tpl-ms-stick","data":flagged},succeed=False)["ok"])
        linked=self.mcp.call("figure_ms_figure",{"doc":doc,"template_id":"tpl-ms-stick",
            "result":{"match":{"hits":[]},"spectrum":{"query_peaks":[[43,100]],"omitted_points":3}}},succeed=False)
        self.assertIn("link/gcms-library",linked["error"])

    def test_spectrum_caption_provenance_and_editable_language(self):
        doc=self.mcp.call("figure_create",{"width_mm":183,"height_mm":145})["doc"]
        for language in ("en","zh"):
            built=self.mcp.call("figure_ms_figure",{"doc":doc,"template_id":"tpl-ms-stick",
                "result":{"query_peaks":[[43,50],[94,100]],"rt_min":5.44},"parameters":{
                    "run_label":"HTL-300-oil","background_window":"5.37-5.38; 5.72-5.73 min",
                    "query_name":"2-methylpyrazine candidate","library_name":"MS-DIAL EI",
                    "library_record_id":"7228","score_scale":"squared cosine (0-1), not NIST SI",
                    "library_score":.67,"mirror_query_peaks":[[43,50],[94,100]],"language":language}})
            svg=self.mcp.call("figure_render",{"doc":built["doc"],"format":"svg"})["svg"]
            for text in ("HTL-300-oil","RT 5.44","5.37-5.38","2-methylpyrazine","MS-DIAL EI","7228","not NIST SI"):
                self.assertIn(text,svg)

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="ms-tools-")
        with patch.dict(os.environ, {"FIGURE_DATA_DIR": cls.temp.name}):
            cls.mcp = MCP()

    @classmethod
    def tearDownClass(cls):
        cls.mcp.close()
        cls.temp.cleanup()

    def test_whitelist_bad_body_missing_cache_and_invalid_parameters(self):
        for args in ({"route": "../chem/mass", "body": {}}, {"route": "gcms/composition", "body": []},
                     {"route": "gcms/composition", "body": {"runs": []}},
                     {"route": "gcms/spectrum", "body": {"sha256": "a" * 64, "rt_min": 1, "confirmed": True}}):
            r = self.mcp.call("figure_ms_analyze", args, succeed=False)
            self.assertFalse(r["ok"])
            self.assertTrue(r["error"])

    def test_registered_route_result_and_canvas_export(self):
        result = self.mcp.call("figure_ms_analyze", {"route": "gcms/composition", "body": {"runs": [
            {"run_label": "A", "condition": 300, "peaks": [{"area": 3, "category": "X"}, {"area": 1, "category": "Y"}]}]}})["result"]
        doc = self.mcp.call("figure_create", {"width_mm": 160, "height_mm": 110})["doc"]
        for template, payload in (("tpl-ms-stick", {"query_peaks": [[43, 30], [57, 50], [94, 100]]}),
                                  ("tpl-gcms-class-composition", result)):
            built = self.mcp.call("figure_ms_figure", {"doc": doc, "template_id": template, "result": payload})
            charts = [e for e in built["doc"]["elements"] if e["type"] == "chart"]
            self.assertEqual(len(charts), 1)
            svg = self.mcp.call("figure_render", {"doc": built["doc"], "format": "svg"})["svg"]
            self.assertIn('data-render="ms-', svg)
            path = str(Path(self.temp.name) / (template + ".svg"))
            self.mcp.call("figure_export", {"doc": built["doc"], "format": "svg", "out_path": path})
            self.assertIn('data-render="ms-', Path(path).read_text("utf-8"))

    def test_tic_result_transform_and_mirror(self):
        doc = self.mcp.call("figure_create", {"width_mm": 160, "height_mm": 110})["doc"]
        built = self.mcp.call("figure_ms_figure", {"doc": doc, "template_id": "tpl-gcms-tic-overlay", "result": {"traces": [
            {"run_label": "A", "chart": {"columns": ["rt_min", "raw"], "rows": [[1, 5], [2, 10]]}},
            {"run_label": "B", "chart": {"columns": ["rt_min", "raw"], "rows": [[1, 4], [2, 8]]}}]},
            "parameters": {"offset_fraction": .5}})
        svg = self.mcp.call("figure_render", {"doc": built["doc"], "format": "svg"})["svg"]
        self.assertIn('data-ms-offset="5"', svg)
        built = self.mcp.call("figure_ms_figure", {"doc": doc, "template_id": "tpl-ms-stick", "result": {"query_peaks": [[43, 30], [94, 100]]},
            "parameters": {"top_n": 0, "mirror_query_peaks": [[43, 50], [94, 20]]}})
        svg = self.mcp.call("figure_render", {"doc": built["doc"], "format": "svg"})["svg"]
        self.assertIn('data-abundance="-100"', svg)
        self.assertNotIn('data-ms-peak-label="true"', svg)

    def test_composition_figure_default_merges_only_for_presentation(self):
        result = self.mcp.call("figure_ms_analyze", {"route":"gcms/composition","body":{"runs":[
            {"run_label":"A","condition":300,"peaks":[
                {"area":97,"category":"主类"},{"area":1,"category":"微量甲"},{"area":2,"category":"未归类"}]},
            {"run_label":"B","condition":320,"peaks":[
                {"area":98,"category":"主类"},{"area":1,"category":"微量甲"},{"area":1,"category":"未归类"}]},
        ]}})["result"]
        self.assertIn("微量甲", result["categories"])
        doc = self.mcp.call("figure_create", {"width_mm":160,"height_mm":110})["doc"]
        built = self.mcp.call("figure_ms_figure", {
            "doc":doc,"template_id":"tpl-gcms-class-composition","result":result,
        })
        chart = next(e["chart"] for e in built["doc"]["elements"] if e["type"] == "chart")
        label = "其他（各条件均 <2%）"
        rows = chart["data"]["inline"]["rows"]
        self.assertTrue(any(row[2] == label for row in rows))
        self.assertFalse(any(row[2] == "微量甲" for row in rows))
        self.assertEqual(chart["data"]["source_info"]["ms_figure"]["merge_below_pct"], 2)
        self.assertIn("微量甲", " ".join(built["warnings"]))

    def test_figure_rejects_invalid_input(self):
        doc = self.mcp.call("figure_create", {})["doc"]
        for patch_args in ({"template_id": "tpl-line"}, {"parameters": {"top_n": -1}}, {"result": {"query_peaks": [[43, -1]]}}):
            args = {"doc": doc, "template_id": "tpl-ms-stick", "result": {"query_peaks": [[43, 10]]}, **patch_args}
            self.assertFalse(self.mcp.call("figure_ms_figure", args, succeed=False)["ok"])

    def test_publication_parameters_notes_language_and_warning_through_mcp(self):
        doc = self.mcp.call("figure_create", {"width_mm": 89, "height_mm": 145, "journal_id": "nature-single"})["doc"]
        source = {"chart_rows": [[300, "吡嗪类", 80], [300, "酸类", 20]],
                  "figure_notes": ["Percent basis: all integrated peak area.", "Kept share: 82%."],
                  "report_rule": {"rule_label": "User-selected rule: top 50 peaks"}}
        missing = self.mcp.call("figure_ms_figure", {"doc": doc, "template_id": "tpl-gcms-class-composition", "result": source})
        self.assertIn("Missing label_map: 吡嗪类", missing["warnings"])
        for language in ("en", "zh"):
            built = self.mcp.call("figure_ms_figure", {"doc": doc, "template_id": "tpl-gcms-class-composition", "result": source,
                "parameters": {"language": language, "label_map": {"吡嗪类": "Pyrazines", "酸类": "Acids"},
                               "horizontal": True, "value_label_min_pct": 10}})
            self.assertFalse(any("Missing label_map:" in w for w in built["warnings"]))
            svg = self.mcp.call("figure_render", {"doc": built["doc"], "format": "svg"})["svg"]
            self.assertIn("吡嗪类" if language == "zh" else "Pyrazines", svg)
            self.assertIn("User-selected rule: top 50 peaks", svg)
            self.assertIn("Kept share: 82%", svg)
            self.assertIn('data-ms-value-label="true"', svg)
        mirror = self.mcp.call("figure_ms_figure", {"doc": doc, "template_id": "tpl-ms-stick",
            "result": {"query_peaks": [[43.1, 10], [94.1, 20]]}, "parameters": {
                "nominal_mass": True, "mirror_query_peaks": [[43, 20], [94, 10]], "library_name": "User library",
                "library_score": 88, "normalization_note": True, "journal_id": "acs-single"}})
        svg = self.mcp.call("figure_render", {"doc": mirror["doc"], "format": "svg"})["svg"]
        self.assertIn('data-ms-nominal="true"', svg)
        self.assertIn('data-abundance="-100"', svg)
        self.assertIn("User library", svg)
        self.assertIn("score = 88", svg)
        for fmt, magic in (("png", b"\x89PNG\r\n\x1a\n"), ("pdf", b"%PDF-")):
            path = Path(self.temp.name) / ("publication-mirror." + fmt)
            self.mcp.call("figure_export", {"doc": mirror["doc"], "format": fmt, "dpi": 300, "out_path": str(path)})
            self.assertTrue(path.read_bytes().startswith(magic))

    def test_new_options_reject_bad_shapes_before_document_change(self):
        doc = self.mcp.call("figure_create", {})["doc"]
        for parameters in ({"language": "fr"}, {"label_map": []}, {"label_map": {"A": ""}},
                           {"figure_notes": "caption"}, {"x_range": [5, 1]}, {"x_range": [0, True]},
                           {"nominal_mass": "yes"}, {"library_score": "88"}, {"journal_id": "unknown"},
                           {"allow_preview": "true"}, {"rt_min": True}, {"background_window": []}):
            r = self.mcp.call("figure_ms_figure", {"doc": doc, "template_id": "tpl-ms-stick",
                "result": {"query_peaks": [[43, 10]]}, "parameters": parameters}, succeed=False)
            self.assertFalse(r["ok"], parameters)

    def test_ms_document_preserves_unsupported_export_failure(self):
        import copy
        doc = self.mcp.call("figure_create", {"width_mm": 160, "height_mm": 110})["doc"]
        doc = self.mcp.call("figure_ms_figure", {"doc": doc, "template_id": "tpl-ms-stick",
            "result": {"query_peaks": [[43, 10], [94, 20]]}})["doc"]
        broken = copy.deepcopy(doc["elements"][0])
        broken["id"] = "broken-chart"
        broken["chart"]["chartType"] = "treemap"
        broken["chart"].pop("characterization")
        doc["elements"].append(broken)
        path = str(Path(self.temp.name) / "must-not-exist.svg")
        r = self.mcp.call("figure_export", {"doc": doc, "format": "svg", "out_path": path}, succeed=False)
        self.assertFalse(r["ok"])
        self.assertFalse(Path(path).exists())

    def test_isotope_pattern_stick_high_scan_tic_and_mcp_style_preset(self):
        import numpy as np
        from ms import store, dispatch
        iso = self.mcp.call("figure_ms_analyze", {
            "route": "chem/isotope-pattern",
            "body": {"formula": "C10H8", "charge": 1},
        })["result"]
        doc = self.mcp.call("figure_create", {"width_mm": 160, "height_mm": 110})["doc"]
        built_iso = self.mcp.call("figure_ms_figure", {
            "doc": doc, "template_id": "tpl-ms-stick", "result": iso,
        })
        self.assertTrue(built_iso["ok"])
        iso_rows = built_iso["doc"]["elements"][0]["chart"]["data"]["inline"]["rows"]
        self.assertAlmostEqual(max(r[1] for r in iso_rows), 100.0, places=6)

        # >10,000 scan chromatogram full-resolution re-request
        sha = "d" * 64
        n = 12000
        store.capture({"source": {"sha256": sha}, "ms_scans": {
            "rt_min": np.linspace(0, 60, n), "ms_level": np.ones(n), "polarity": np.ones(n),
            "centroided": np.ones(n), "offsets": np.arange(n + 1),
            "mz": np.full(n, 43.0), "intensity": np.full(n, 15.0)}}, self.temp.name)
        decimated = dispatch("gcms/chromatogram", {
            "sha256": sha, "confirmed": True, "parameters": {"max_points": 200},
        }, {"data_dir": self.temp.name})
        self.assertTrue(decimated["chart"]["decimated"])
        built_tic = self.mcp.call("figure_ms_figure", {
            "doc": doc, "template_id": "tpl-gcms-tic-overlay", "result": decimated,
        })
        self.assertEqual(len(built_tic["doc"]["elements"][0]["chart"]["data"]["inline"]["rows"]), n)

        # MCP explicit mapping + apply_chart_style(style_id) through bridge.js
        created = self.mcp.call("figure_create_chart", {
            "doc": doc,
            "data": {"inline": {"columns": ["保留时间", "备用列", "目标列"], "rows": [[1, 2, 10], [2, 4, 20]]}},
            "template_id": "tpl-line",
            "mapping": {"x": "保留时间", "y": "目标列"},
        })
        self.assertEqual(created["warnings"], [])
        cid = next(e["id"] for e in created["doc"]["elements"] if e["type"] == "chart")
        styled = self.mcp.call("figure_apply_edits", {
            "doc": created["doc"],
            "ops": [{"op": "apply_chart_style", "targets": [cid], "style_id": "nature-minimal"}],
        })
        self.assertTrue(styled["ok"])
        self.assertEqual(styled["applied"], 1)


if __name__ == "__main__":
    unittest.main()
