import json
from pathlib import Path
import unittest
import xml.etree.ElementTree as ET

from test_templates_r7 import PRELUDE, node_json


def render(template, data, extra=""):
    return node_json(PRELUDE + "\nrequire('./viewer_static/app/chart-render.js');\n" +
        "const d=%s; const mapping={x:d.columns[0],y:d.columns[1]}; if(d.columns.length===3) mapping.group=d.columns[2]; const b=FigPresets.templateFromStats(%s,d,{mapping}); const s=b.elements.find(e=>e.type==='chart').chart;" % (json.dumps(data), json.dumps(template)) +
        extra + "console.log(JSON.stringify({spec:s,svg:FigData.renderChartSVG(s,{width_mm:160,height_mm:100,dpi:100})}));")


class MSTemplateTests(unittest.TestCase):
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
        self.assertIn("不等于质量分数", r["svg"])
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

    def test_large_composition_legend_has_distinct_color_variants(self):
        r = render("tpl-gcms-class-composition", {"columns": ["Condition", "Area", "Category"],
            "rows": [["300 °C", 100 / 12, "Class %02d" % i] for i in range(12)]})
        bars = ET.fromstring(r["svg"]).findall(".//rect[@data-chart-part='series']")
        self.assertEqual(len(bars), 12)
        self.assertEqual(len({b.get("fill") for b in bars}), 12)

    def test_composition_merge_greys_and_reuse_texture(self):
        data = {"columns":["Condition","Area","Category"],"rows":[
            ["300",96,"Main"],["300",1,"Tiny"],["300",3,"未归类"],
            ["320",97,"Main"],["320",1,"Tiny"],["320",2,"未归类"],
        ]}
        merged = render("tpl-gcms-class-composition", data,
            "s.data.source_info=s.data.source_info||{}; s.data.source_info.ms_figure={merge_below_pct:2,unassigned_label:'未归类'};")
        root = ET.fromstring(merged["svg"])
        self.assertIn("其他（各条件均 <2%）", "".join(root.itertext()))
        fills = {bar.get("fill") for bar in root.findall(".//rect[@data-chart-part='series']")}
        self.assertIn("#777777", fills)
        self.assertIn("#B8B8B8", fills)

        many = {"columns":["Condition","Area","Category"],
                "rows":[["300",10,"C%02d" % i] for i in range(14)]}
        reused = render("tpl-gcms-class-composition", many,
            "s.data.source_info=s.data.source_info||{}; s.data.source_info.ms_figure={merge_below_pct:2};")
        self.assertIn('stroke-opacity="0.55"', reused["svg"])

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
