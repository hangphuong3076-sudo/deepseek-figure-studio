import json
from pathlib import Path
import unittest
import xml.etree.ElementTree as ET

from test_templates_r7 import PRELUDE, node_json


def render(template, data, extra="", width=160, height=100):
    return node_json(PRELUDE + "\nrequire('./viewer_static/app/chart-render.js');\n" +
        "const d=%s; const mapping={x:d.columns[0],y:d.columns[1]}; if(d.columns.length===3) mapping.group=d.columns[2]; const b=FigPresets.templateFromStats(%s,d,{mapping}); const s=b.elements.find(e=>e.type==='chart').chart;" % (json.dumps(data), json.dumps(template)) +
        extra + "console.log(JSON.stringify({spec:s,svg:FigData.renderChartSVG(s,{width_mm:%s,height_mm:%s,dpi:100})}));" % (width, height))


def assert_label_boxes(case, svg, width, height, selector=".//text[@data-ms-peak-label='true']"):
    boxes = [tuple(map(float, e.get("data-ms-text-box").split(","))) for e in ET.fromstring(svg).findall(selector)]
    for i, (x, y, w, h) in enumerate(boxes):
        case.assertGreaterEqual(x, -0.01)
        case.assertGreaterEqual(y, -0.01)
        case.assertLessEqual(x + w, width * 100 / 25.4 + 0.01)
        case.assertLessEqual(y + h, height * 100 / 25.4 + 0.01)
        for bx, by, bw, bh in boxes[i + 1:]:
            case.assertFalse(x < bx + bw and bx < x + w and y < by + bh and by < y + h,
                             "Overlapping print labels: %s %s" % ((x, y, w, h), (bx, by, bw, bh)))


class MSTemplateTests(unittest.TestCase):
    def test_seven_trace_colors_contrast_on_white_and_match_labels(self):
        rows = [[x, y, "Run %d" % i] for i in range(7) for x, y in ((1, 2), (2, 8), (3, 1))]
        data = {"columns": ["rt", "I", "run"], "rows": rows}
        for palette in ("okabe-ito", "tol-muted", "tol-bright"):
            r = render("tpl-gcms-tic-overlay", data, "s.paletteId=%s;" % json.dumps(palette), height=150)
            root = ET.fromstring(r["svg"])
            lines = root.findall(".//polyline")
            labels = root.findall(".//text[@data-ms-trace-label='true']")
            self.assertEqual(len(lines), 7)
            colors = [line.get("stroke") for line in lines]
            self.assertEqual(colors, [label.get("fill") for label in labels])
            self.assertEqual(len(set(colors)), 7)
            for color in colors:
                rgb = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
                linear = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in rgb]
                luminance = sum(v * w for v, w in zip(linear, (.2126, .7152, .0722)))
                self.assertGreaterEqual(1.05 / (luminance + .05), 4.5, color)
            self.assertEqual(r["spec"]["data"]["inline"]["rows"], rows)

    def test_spectrum_auto_range_uses_both_sides_and_preserves_weak_points_and_pins(self):
        data = {"columns": ["mz", "I"], "rows": [
            [0, 0], [39, 20000], [40, 21000], [94, 100000], [399, .01],
            [39, -20], [40, -21], [94, -100], [120, -1]]}
        for width in (89, 183):
            for meta in ({}, {"x_range": [0, 200]}, {"peak_labels": [{"x": 399, "label": "Pinned weak ion"}]}):
                r = render("tpl-ms-stick", data, "s.data.source_info={ms_figure:%s};" % json.dumps(meta), width=width, height=160)
                root = ET.fromstring(r["svg"])
                bounds = float(root.get("data-ms-x-min")), float(root.get("data-ms-x-max"))
                if "x_range" in meta:
                    self.assertEqual(bounds, (0, 200))
                else:
                    self.assertLess(bounds[0], 39)
                    self.assertGreater(bounds[1], 399 if meta.get("peak_labels") else 120)
                    self.assertLess(bounds[1], 460 if meta.get("peak_labels") else 150)
                self.assertEqual(len(root.findall(".//line[@data-ms-stick='true']")), len(data["rows"]))
                labels = [e.text for e in root.findall(".//text[@data-ms-peak-label='true']")]
                self.assertEqual(labels.count("94"), 2)
                if meta.get("peak_labels"):
                    self.assertIn("Pinned weak ion", labels)
                else:
                    self.assertIn("Display cropped", r["svg"])
                    self.assertIn("source data.", " ".join(root.itertext()))
                self.assertEqual(r["spec"]["data"]["inline"]["rows"], data["rows"])
                assert_label_boxes(self, r["svg"], width, 160, ".//text[@data-ms-text-box]")

    def test_composition_reserves_neutrals_and_swatches_match_even_with_grey_palette(self):
        data = {"columns": ["Run", "Area", "Category"], "rows":
                [["A", 5, "Other N-heterocycles"]] + [["A", 5, "Class %02d" % i] for i in range(12)] +
                [["A", 30, "未归类"], ["A", 5, "其他（各条件均 <2%）"]]}
        for palette in ("tol-muted", "okabe-ito", "colorbrewer-greys"):
            r = render("tpl-gcms-class-composition", data, "s.paletteId=%s;" % json.dumps(palette), height=170)
            root = ET.fromstring(r["svg"])
            fills = {e.get("data-ms-category"): e.get("fill") for e in root.findall(".//rect[@data-ms-category]")}
            swatches = {e.get("data-ms-swatch"): e.get("fill") for e in root.findall(".//rect[@data-ms-swatch]")}
            self.assertEqual(fills, swatches)
            self.assertEqual(fills["未归类"], "#777777")
            self.assertEqual(fills["其他（各条件均 <2%）"], "#B8B8B8")
            for category, fill in fills.items():
                if category in ("未归类", "其他（各条件均 <2%）"):
                    continue
                if fill.startswith("url"):
                    fill = root.find(".//pattern[@id='%s']/rect" % fill[5:-1]).get("fill")
                rgb = [int(fill[i:i + 2], 16) for i in (1, 3, 5)]
                self.assertGreater(max(rgb) - min(rgb), 24, category)

    def test_composition_run_keys_mean_caption_and_condition_axis_metadata(self):
        bars=[{"key":"A","label":"300 (A)","condition_unit":"°C","condition_label":"Temperature","run_labels":["A"],"n":1,"sd":{}},
              {"key":"B","label":"300 (B)","condition_unit":"°C","condition_label":"Temperature","run_labels":["B"],"n":1,"sd":{}}]
        data={"columns":["Run","Area","Category"],"rows":[["A",75,"X"],["A",25,"Y"],["B",25,"X"],["B",75,"Y"]]}
        r=render("tpl-gcms-class-composition",data,"s.data.source_info={ms_figure:{bars:%s}};" % json.dumps(bars),height=150)
        root=ET.fromstring(r["svg"])
        rects=root.findall(".//rect[@data-ms-run]")
        self.assertEqual({b.get("data-ms-run") for b in rects},{"A","B"})
        self.assertEqual({k:sum(float(b.get("data-ms-value")) for b in rects if b.get("data-ms-run")==k) for k in ("A","B")},{"A":100,"B":100})
        self.assertIn("300 (A)",r["svg"])
        self.assertIn("Temperature (°C)",r["svg"])

    def test_tic_honors_labels_title_normalized_axis_and_single_trace_no_offset(self):
        data={"columns":["RT","I","Run"],"rows":[[1,1,"A"],[2,2,"A"]]}
        r=render("tpl-gcms-tic-overlay",data,"s.characterization.y_label='TIC (counts)';s.axes.title='Supplied title';")
        self.assertIn("TIC (counts)",r["svg"])
        self.assertIn("Supplied title",r["svg"])
        self.assertNotIn("Vertical offset",r["svg"])
        data["rows"] += [[1,.2,"B"],[2,1,"B"]]
        r=render("tpl-gcms-tic-overlay",data,"s.characterization.normalize='max_to_unity';")
        self.assertIn("Relative TIC (offset)",r["svg"])

    def test_stick_zero_baseline_and_normalization(self):
        r = render("tpl-ms-stick", {"columns": ["m/z", "Intensity"], "rows": [[43, 20], [44, 10], [94, 40]]})
        root = ET.fromstring(r["svg"])
        sticks = root.findall(".//line[@data-ms-stick='true']")
        self.assertEqual(len(sticks), 3)
        self.assertEqual({x.get("y1") for x in sticks}, {root.get("data-ms-zero-y")})
        self.assertTrue(all(x.get("x1") == x.get("x2") for x in sticks))
        self.assertEqual([x.get("data-abundance") for x in sticks], ["50", "25", "100"])
        self.assertFalse(root.findall(".//polyline"))
        self.assertEqual(r["spec"]["data"]["inline"]["rows"], [[43, 20], [44, 10], [94, 40]])

    def test_top_labels_do_not_overlap_even_for_close_masses(self):
        r = render("tpl-ms-stick", {"columns": ["m/z", "Intensity"], "rows": [[100, 100], [100.01, 99], [100.02, 98], [150, 5]]},
                   "s.data.source_info={ms_figure:{top_n:3}};")
        labels = ET.fromstring(r["svg"]).findall(".//text[@data-ms-peak-label='true']")
        self.assertEqual(len(labels), 3)
        for a, b in zip(labels, labels[1:]):
            self.assertGreater(abs(float(a.get("y")) - float(b.get("y"))), 8)
        self.assertEqual([e.text for e in labels], ["100", "100.01", "100.02"])

    def test_mirror_from_same_zero_baseline(self):
        r = render("tpl-ms-stick", {"columns": ["m/z", "Intensity"], "rows": [[43, 100], [94, -200]]})
        root = ET.fromstring(r["svg"])
        sticks = root.findall(".//line[@data-ms-stick='true']")
        y0 = float(root.get("data-ms-zero-y"))
        self.assertLess(float(sticks[0].get("y2")), y0)
        self.assertGreater(float(sticks[1].get("y2")), y0)

    def test_tic_offset_is_global_max_fraction_and_end_labels(self):
        data = {"columns": ["Retention time", "Intensity", "Run"], "rows": [[0, 10, "A"], [1, 20, "A"], [0, 30, "B"], [1, 40, "B"]]}
        r = render("tpl-gcms-tic-overlay", data, "s.characterization.offset_each_series=.5;")
        root = ET.fromstring(r["svg"])
        self.assertEqual([float(p.get("data-ms-offset")) for p in root.findall(".//polyline")], [0, 20])
        self.assertEqual([p.text for p in root.findall(".//text[@data-ms-trace-label='true']")], ["A", "B"])
        self.assertIn("offset = 0.5", r["svg"])

    def test_composition_caption_and_raw_totals_preserved(self):
        r = render("tpl-gcms-class-composition", {"columns": ["Condition", "Area", "Category"],
            "rows": [["300", 60, "A"], ["300", 40, "B"], ["320", 20, "A"], ["320", 80, "B"]]})
        self.assertIn("Peak area % is not mass %", r["svg"])
        self.assertEqual(r["spec"]["chartType"], "bar_stacked")
        for condition in ("300", "320"):
            self.assertEqual(sum(r[1] for r in r["spec"]["data"]["inline"]["rows"] if r[0] == condition), 100)

    def test_existing_chart_output_is_byte_identical(self):
        r = node_json(PRELUDE + r"""
const charts=['tpl-line','tpl-xrd-stack','tpl-xps-stack','tpl-bar-stacked'].map(id=>FigPresets.templateFromStats(id,
 {columns:['x','Intensity','Sample'],rows:[[1,2,'A'],[2,3,'A'],[1,3,'B'],[2,4,'B']]},
 {mapping:id==='tpl-line'?{x:'x',y:'Intensity'}:{x:'x',y:'Intensity',group:'Sample'}}).elements.find(e=>e.type==='chart').chart);
const o={width_mm:120,height_mm:90,dpi:100};
const before=charts.map(s=>FigData.renderChartSVG(s,o));
require('./viewer_static/app/chart-render.js');
console.log(JSON.stringify(charts.map((s,i)=>before[i]===FigData.renderChartSVG(s,o))));
""")
        self.assertEqual(r, [True] * 4)

    def test_large_composition_legend_distinguishes_reused_palette_by_hatch(self):
        r = render("tpl-gcms-class-composition", {"columns": ["Condition", "Area", "Category"],
            "rows": [["300 °C", 100 / 12, "Class %02d" % i] for i in range(12)]})
        bars = ET.fromstring(r["svg"]).findall(".//rect[@data-chart-part='series']")
        self.assertEqual(len(bars), 12)
        self.assertEqual(len({b.get("fill") for b in bars}), 12)
        self.assertIn('stroke-opacity="0.55"', r["svg"])

    def test_composition_merge_greys_and_reuse_texture(self):
        data = {"columns":["Condition","Area","Category"],"rows":[
            ["300",96,"Main"],["300",1,"Tiny"],["300",3,"未归类"],
            ["320",97,"Main"],["320",1,"Tiny"],["320",2,"未归类"],
        ]}
        merged = render("tpl-gcms-class-composition", data,
            "s.data.source_info=s.data.source_info||{}; s.data.source_info.ms_figure={merge_below_pct:2,unassigned_label:'未归类'};")
        root = ET.fromstring(merged["svg"])
        self.assertIn("Other (each &lt;2%)", merged["svg"])
        fills = {bar.get("fill") for bar in root.findall(".//rect[@data-chart-part='series']")}
        self.assertIn("#777777", fills)
        self.assertIn("#B8B8B8", fills)

        many = {"columns":["Condition","Area","Category"],
                "rows":[["300",10,"C%02d" % i] for i in range(14)]}
        reused = render("tpl-gcms-class-composition", many,
            "s.data.source_info=s.data.source_info||{}; s.data.source_info.ms_figure={merge_below_pct:2};")
        self.assertIn('stroke-opacity="0.55"', reused["svg"])

    def test_tic_named_and_numbered_cluster_labels_crop_and_trace_binding(self):
        data = {"columns": ["RT", "TIC", "Run"], "rows": [
            [x, y, run] for run in ("260 oil", "300 oil")
            for x, y in ((5.439, 100), (22.7, 200), (22.8, 180), (23, 220), (23.1, 160), (25, 10))]}
        labels = [{"x": x, "label": name, "run_label": "300 oil"} for x, name in (
            (22.7, "Hexadecanoic acid"), (22.8, "Methyl hexadecanoate"), (23, "Octadecanoic acid"), (23.1, "Unsaturated fatty acid"))]
        for numbered in (False, True):
            meta = {"peak_labels": labels, "numbered_labels": numbered, "x_range": [22.6, 23.2],
                    "normalization_note": "Raw intensities; no normalization."}
            r = render("tpl-gcms-tic-overlay", data,
                       "s.data.source_info={ms_figure:%s};" % json.dumps(meta), width=89, height=170)
            root = ET.fromstring(r["svg"])
            self.assertEqual(len(root.findall(".//text[@data-ms-peak-label='true']")), 4)
            self.assertEqual(len(root.findall(".//line[@data-ms-leader='true']")), 4)
            trace = root.findall(".//polyline")[1]
            vertices = {tuple(map(float, pair.split(","))) for pair in trace.get("points").split()}
            for line in root.findall(".//line[@data-ms-leader='true']"):
                self.assertIn((float(line.get("x1")), float(line.get("y1"))), vertices)
            self.assertIn("no normalization", r["svg"])
            if numbered:
                self.assertIn("1. Hexadecanoic acid", r["svg"])
                self.assertEqual([e.text for e in root.findall(".//text[@data-ms-peak-label='true']")], ["1", "2", "3", "4"])
            assert_label_boxes(self, r["svg"], 89, 170)
            assert_label_boxes(self, r["svg"], 89, 170, ".//text[@data-ms-text-box]")

    def test_tic_and_stick_axis_and_builtin_note_language(self):
        for template, data in (("tpl-ms-stick", {"columns": ["mz", "I"], "rows": [[43, 100]]}),
                               ("tpl-gcms-tic-overlay", {"columns": ["RT", "I", "Run"], "rows": [[1, 1, "A"], [2, 2, "A"]]})):
            for language in ("en", "zh"):
                r = render(template, data, "s.data.source_info={ms_figure:{language:%s,normalization_note:true}};" % json.dumps(language))
                text = "".join(ET.fromstring(r["svg"]).itertext())
                if template == "tpl-ms-stick":
                    self.assertIn("相对丰度" if language == "zh" else "Relative abundance", text)
                    self.assertIn("基峰独立归一" if language == "zh" else "normalized independently", text)
                else:
                    self.assertIn("保留时间" if language == "zh" else "Retention time", text)
                    self.assertIn("保留原始 TIC" if language == "zh" else "Raw TIC intensities", text)

    def test_nominal_mass_and_mirror_labels_independent_base_peaks_and_note(self):
        r = render("tpl-ms-stick", {"columns": ["mz", "Intensity"], "rows": [
            [93.9, 40], [94.1, 20], [95.2, 30], [94, -300], [95, -600]]},
            "s.data.source_info={ms_figure:{nominal_mass:true,top_n:3,library_name:'User EI library',library_score:87.4,normalization_note:true}};",
            width=89, height=105)
        root = ET.fromstring(r["svg"])
        self.assertEqual({e.text for e in root.findall(".//text[@data-ms-peak-label='true']")}, {"94", "95"})
        self.assertIn('data-abundance="100"', r["svg"])
        self.assertIn('data-abundance="-100"', r["svg"])
        self.assertIn("score = 87.4", r["svg"])
        self.assertIn("User EI library", r["svg"])
        assert_label_boxes(self, r["svg"], 89, 105, ".//text[@data-ms-text-box]")

    def test_composition_bilingual_map_notes_horizontal_values_and_legend_order(self):
        data = {"columns": ["Condition", "Area", "Category"], "rows": [
            ["300", 60, "吡嗪类"], ["300", 35, "酸类"], ["300", 5, "未归类"]]}
        for language in ("en", "zh"):
            for horizontal in (False, True):
                meta = {"language": language, "horizontal": horizontal, "value_label_min_pct": 10,
                        "label_map": {"吡嗪类": "Pyrazines", "酸类": "Acids"},
                        "figure_notes": ["Percent basis: all integrated area.", "Kept share: 83%."],
                        "report_rule": {"rule_label": "User rule: top 50 peaks"}}
                r = render("tpl-gcms-class-composition", data, "s.data.source_info={ms_figure:%s};" % json.dumps(meta), width=89, height=125)
                root = ET.fromstring(r["svg"])
                self.assertIn("吡嗪类" if language == "zh" else "Pyrazines", "".join(root.itertext()))
                self.assertIn("峰面积" if language == "zh" else "Peak area (%)", "".join(root.itertext()))
                self.assertIn("Kept share: 83%", r["svg"])
                self.assertIn("User rule: top 50 peaks", r["svg"])
                self.assertEqual([e.text for e in root.findall(".//text[@data-ms-value-label='true']")], ["60%", "35%"])
                bars = root.findall(".//rect[@data-chart-part='series']")
                legend = root.findall(".//text[@data-ms-legend='true']")
                self.assertEqual([e.get("data-ms-category") for e in bars], [e.get("data-ms-category") for e in legend])
                assert_label_boxes(self, r["svg"], 89, 125, ".//text[@data-ms-text-box]")

    def test_missing_english_category_is_preserved_and_warned(self):
        r = render("tpl-gcms-class-composition", {"columns": ["x", "y", "group"], "rows": [[300, 100, "用户类别"]]})
        root = ET.fromstring(r["svg"])
        self.assertEqual(json.loads(root.get("data-ms-warnings")), ["Missing label_map: 用户类别"])
        self.assertIn("用户类别", "".join(root.itertext()))

    def test_segment_threshold_never_silently_drops_requested_values(self):
        data = {"columns": ["x", "y", "group"], "rows": [
            [str(i), value, category] for i in range(5) for category, value in
            (("A", 39.6), ("B", 10.1), ("C", 5.1), ("D", 45.2))]}
        r = render("tpl-gcms-class-composition", data,
                   "s.data.source_info={ms_figure:{value_label_min_pct:5}};", width=89, height=120)
        root = ET.fromstring(r["svg"])
        self.assertEqual(len(root.findall(".//text[@data-ms-value-label='true']")), 20)
        self.assertEqual({e.text for e in root.findall(".//text[@data-ms-value-label='true']")}, {"40%", "10%", "5%", "45%"})
        self.assertEqual(r["spec"]["data"]["inline"]["rows"], data["rows"])
        assert_label_boxes(self, r["svg"], 89, 120, ".//text[@data-ms-text-box]")
        wide = render("tpl-gcms-class-composition", data,
                      "s.data.source_info={ms_figure:{value_label_min_pct:5}};", width=183, height=120)
        self.assertIn("39.6%", wide["svg"])
        crowded = {**data, "rows": [[r[0] + " long run", r[1], r[2]] for r in data["rows"]]}
        with self.assertRaisesRegex(AssertionError, "组成值标签空间不足"):
            render("tpl-gcms-class-composition", crowded,
                   "s.data.source_info={ms_figure:{horizontal:true,value_label_min_pct:5}};", width=89, height=120)

    def test_presets_at_single_double_width_and_title_as_caption(self):
        for journal, width in (("nature-single", 89), ("nature-double", 183), ("acs-single", 85)):
            r = render("tpl-ms-stick", {"columns": ["m/z", "I"], "rows": [[43, 1], [94, 2]]},
                       "s.journalId=%s;s.title='Sample title';" % json.dumps(journal), width=width, height=95)
            presets = json.loads((Path(__file__).parent.parent / "presets/journals.json").read_text("utf-8"))["presets"]
            preset = next(p for p in presets if p["id"] == journal)
            root = ET.fromstring(r["svg"])
            self.assertIn(preset["font_family"], root.get("font-family"))
            self.assertAlmostEqual(float(root.find(".//text").get("font-size")), preset["base_font_pt"] * 100 / 72, delta=.001)
            self.assertAlmostEqual(float(root.find(".//line").get("stroke-width")), preset["line_width_pt"] * 100 / 72, delta=.001)
            self.assertEqual([e.text for e in root.findall(".//text[@data-ms-caption='true']")], ["Sample title"])

    def test_new_previews_are_actual_ms_renders(self):
        result = node_json(PRELUDE + r"""
require('./viewer_static/app/chart-render.js'); require('./viewer_static/app/template-preview.js');
console.log(JSON.stringify(['tpl-gcms-tic-overlay','tpl-ms-stick','tpl-gcms-class-composition'].map(id=>TemplatePreview.svg(FigPresets.template(id)))));
""")
        for svg in result:
            self.assertIn('data-render="ms-', svg)

    def test_async_ms_previews_do_not_use_legacy_backend(self):
        result = node_json(PRELUDE + r"""
require('./viewer_static/app/chart-render.js'); require('./viewer_static/app/template-preview.js');
let calls=0;
global.Backend={available:true,renderChart:async()=>{calls++;return {svg:'<svg>WRONG CONNECTED LINE</svg>'};}};
Promise.all(['tpl-gcms-tic-overlay','tpl-ms-stick','tpl-gcms-class-composition'].map(id=>TemplatePreview.svgAsync(FigPresets.template(id))))
 .then(svgs=>console.log(JSON.stringify({calls,ok:svgs.every(svg=>svg.includes('data-render="ms-'))})));
""")
        self.assertEqual(result, {"calls": 0, "ok": True})


if __name__ == "__main__":
    unittest.main()
