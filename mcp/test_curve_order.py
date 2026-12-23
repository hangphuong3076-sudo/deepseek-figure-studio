"""Native line paths must preserve scan direction on request, including after restyling."""

import os
from pathlib import Path
import subprocess
import unittest

HERE = Path(__file__).resolve().parent
JS = r"""
const assert = require('node:assert/strict');
const fs = require('fs');
for (const f of ['figdoc', 'ops', 'palette', 'presets', 'data', 'render']) require('./lib/'+f+'.js');
const bundle = Object.fromEntries(['journals','templates','palettes','styles']
  .map(name => [name, JSON.parse(fs.readFileSync('../presets/'+name+'.json','utf8'))]));
FigPresets.load(bundle);
function make(rows, type='line', columns=['x','y'], mapping={x:'x',y:'y'}) {
  const spec=FigData.makeChartElement({columns,rows},{chart_type:type,mapping}).chart;
  spec.presentation={plot:{lineOrder:'input'}};
  return spec;
}
function render(spec, compactMarks=false) {
  return FigData.renderChartSVG(spec,{width_mm:130,height_mm:85,dpi:300,compactMarks});
}
function paths(spec, compactMarks=false) {
  return render(spec,compactMarks).match(/<path[^>]*data-x-scale="[^"]+"[^>]*>/g);
}
function scale(path,axis) {
  const [a,b,c,d]=path.match(new RegExp('data-'+axis+'-scale="([^"]+)"'))[1].split(' ').map(Number);
  return v=>c+(v-a)*(d-c)/(b-a);
}
function check(path, rows) {
  const points=[...path.matchAll(/[ML] ([-\d.]+) ([-\d.]+)/g)];
  assert.equal(points.length,rows.length);
  const sx=scale(path,'x'),sy=scale(path,'y');
  points.forEach(([,x,y],i)=>{
    assert.ok(Math.abs(Number(x)-sx(rows[i][0]))<.04,'x vertex '+i);
    assert.ok(Math.abs(Number(y)-sy(rows[i][1]))<.04,'y vertex '+i);
  });
}
const scan = [[0,5],[2,6],[1,7],[-1,8],[0,9]];
"""


class CurveOrder(unittest.TestCase):
    def js(self, code):
        env = dict(os.environ)
        env.pop("DEEPSEEK_API_KEY", None)
        env.pop("ELECTRON_RUN_AS_NODE", None)
        proc = subprocess.run(
            ["node", "-"],
            input=JS + code,
            encoding="utf8",
            env=env,
            capture_output=True,
            cwd=HERE,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[:2000])

    def test_explicit_source_fallback_legacy_and_provenance(self):
        self.js(
            r"""
const spec=make(scan);
const original=JSON.stringify(spec.data.inline);
check(paths(spec)[0],scan);
assert.match(paths(spec)[0],/data-line-order="input"/);
const points=FigData.getChartPoints(spec).points;
assert.deepEqual(points.map(p=>p.source_row),[0,1,2,3,4]);
assert.deepEqual(points[0].transforms.sort,{applied:false,by:'input',mode:'num'});
delete spec.presentation;
const sorted=scan.slice().sort((a,b)=>a[0]-b[0]);
check(paths(spec)[0],sorted);
spec.data.source_info={instrument:{technique:'cv'}};
check(paths(spec)[0],sorted);
spec.data.source_info.line_order='input';
check(paths(spec)[0],scan);
spec.presentation={plot:{lineOrder:'x'}};
check(paths(spec)[0],sorted);
assert.ok(FigData.getChartPoints(spec).points[0].transforms.sort.applied);
assert.equal(JSON.stringify(spec.data.inline),original);
spec.presentation.plot.lineOrder='wrong';
assert.throws(()=>render(spec),/lineOrder/);
"""
        )

    @unittest.skipUnless((HERE/"fixtures/instruments").is_dir(), "本地 ZIP 未附带仪器原始测试文件")
    def test_autolab_cv_raw_vertices(self):
        self.js(
            r"""
const raw=fs.readFileSync('./fixtures/instruments/autolab_nova_ascii_julschleinitz_cv.txt','utf8');
const rows=raw.trim().split(/\r?\n/).slice(1).map(line=>{
  const fields=line.split(';');
  return [0,2].map(i=>Number(fields[i].replace(',','.')));
});
assert.equal(rows.length,102);
assert.ok(rows.some((r,i)=>i&&r[0]<rows[i-1][0]));
assert.ok(rows.some((r,i)=>i&&r[0]>rows[i-1][0]));
const path=paths(make(rows))[0];
assert.equal(path.match(/M /g).length,1);
check(path,rows);
"""
        )

    def test_grouped_source_order_and_error_bars(self):
        self.js(
            r"""
const rows=scan.flatMap(([x,y],i)=>[[x,y,'a',i+1],[x,y+100,'b',i+2]]);
const spec=make(rows,'line_multi',['x','y','group','sd'],{x:'x',y:'y',group:'group',error:'sd'});
spec.axes.y2={series:['b'],label:'right'};
spec.statistics={uncertainty_source:'column',uncertainty_column:'sd',spread:'SD'};
const p=paths(spec);
check(p[0],scan);
check(p[1],scan.map(([x,y])=>[x,y+100]));
const bars=[...render(spec).matchAll(/data-chart-part="error-bar" data-row="(\d+)" d="M ([\d.]+) ([\d.]+) V ([\d.]+)/g)];
assert.deepEqual(bars.map(b=>+b[1]),[0,2,4,6,8,1,3,5,7,9]);
for(const [,id,px,top,bot] of bars) {
  const [x,y,group,sd]=rows[id], path=p[+id%2], sy=scale(path,'y');
  assert.ok(Math.abs(px-scale(path,'x')(x))<.04);
  assert.ok(Math.abs(top-sy(y+sd))<.04 && Math.abs(bot-sy(y-sd))<.04);
}
spec.presentation.plot.errorStyle='band';
assert.throws(()=>render(spec),/逐点误差棒/);
"""
        )

    def test_wide_dual_axis_and_large_input(self):
        self.js(
            r"""
const rows=scan.map(([x,y])=>[x,y,y*1000]);
const spec=make(rows,'line_multi',['x','y','z'],{x:'x',y:'y',ys:['y','z']});
spec.axes.y2={series:['z'],label:'right'};
const p=paths(spec);
check(p[0],scan);
check(p[1],scan.map(([x,y])=>[x,y*1000]));
const points=FigData.getChartPoints(spec).points;
assert.equal(points.length,rows.length*2);
assert.deepEqual(points.filter(x=>x.series_label==='z').map(x=>x.raw_y),rows.map(r=>r[2]));
const many=Array.from({length:4201},(_,i)=>[i<2100?i:4200-i,100+i]);
const large=make(many);
check(paths(large,true)[0],many);
assert.equal(paths(large,true)[0],paths(large,false)[0]);
const vertical=make([[0,10],[1,11],[1,300]]);
vertical.axes.xMin=-0.5;
vertical.axes.xMax=1.5;
check(paths(vertical)[0],vertical.data.inline.rows);
"""
        )

    def test_bound_scan_edit_render_and_recovery(self):
        self.js(
            r"""
const doc=FigDoc.create({title:'scan',width_mm:130,height_mm:85});
const el=FigData.makeChartElement({columns:['x','y'],rows:scan},{chart_type:'line',mapping:{x:'x',y:'y'}});
doc.elements=[el];
const spec=el.chart;
spec.data.source_info={line_order:'input',scan_mapping:{x:'x',y:'y'}};
const op=lineOrder=>({op:'set_chart_properties',targets:[el.id],properties:{presentation:{plot:{lineOrder}}}});
check(paths(spec)[0],scan);
assert.ok(FigOps.validate(op('input'),doc).ok);
assert.ok(!FigOps.validate(op('x'),doc).ok);
assert.throws(()=>FigOps.apply(doc,op('x')),/采集顺序/);
const original=JSON.stringify(doc);
assert.throws(()=>FigOps.applyAll(doc,[op('input'),op('x')]),/采集顺序/);
assert.equal(JSON.stringify(doc),original);
spec.presentation={plot:{lineOrder:'x'}};
assert.throws(()=>render(spec),/采集顺序/);
assert.throws(()=>FigData.getChartPoints(spec),/采集顺序/);
for(const order of [null,'input']) {
  const fixed=FigOps.applyAll(doc,[op(order)]).doc.elements[0].chart;
  check(paths(fixed)[0],scan);
}
delete spec.data.source_info.scan_mapping;
const manual=FigOps.applyAll(doc,[op('x')]).doc.elements[0].chart;
check(paths(manual)[0],scan.slice().sort((a,b)=>a[0]-b[0]));
"""
        )

    def test_bound_blocks_cannot_be_merged_by_direct_edits(self):
        self.js(
            r"""
const rows=scan.flatMap(([x,y])=>[[x,y,'A',1],[x,y+100,'B',1]]);
const data={columns:['x','y','Block','constant'],rows};
const mapping={x:'x',y:'y',group:'Block'};
const el=FigData.makeChartElement(data,{chart_type:'line_multi',mapping});
const doc=FigDoc.create({title:'blocks',width_mm:130,height_mm:85});
doc.elements=[el];
const spec=el.chart;
spec.data.source_info={line_order:'input',scan_mapping:{...mapping}};
const p=paths(spec);
assert.equal(p.length,2);
check(p[0],scan);
check(p[1],scan.map(([x,y])=>[x,y+100]));
const op={op:'set_chart_properties',targets:[el.id],properties:{presentation:{plot:{lineOrder:'input'}}}};
assert.ok(FigOps.validate(op,doc).ok);
assert.throws(()=>render({...spec,presentation:{plot:{lineOrder:'x'}}}),/采集顺序/);
for(const [chartType,actual] of [['line',mapping],['line_multi',{x:'x',y:'y'}],
    ['line_multi',{...mapping,group:'constant'}],['line_multi',{...mapping,ys:['y','constant']}]]) {
  spec.chartType=chartType;
  spec.mapping=actual;
  assert.throws(()=>render(spec),/Block/);
  assert.ok(!FigOps.validate(op,doc).ok);
  assert.throws(()=>FigOps.apply(doc,op),/Block/);
}
spec.data.source_info.scan_mapping={x:'x',y:'y',ys:['y','constant']};
spec.mapping={x:'x',y:'y',ys:['y','constant']};
assert.equal(paths(spec).length,2);
assert.throws(()=>render({...spec,chartType:'line'}),/多列扫描/);
"""
        )

    def test_operations_validation_style_and_templates(self):
        self.js(
            r"""
const doc=FigDoc.create({title:'CV',width_mm:130,height_mm:85});
const el=FigData.makeChartElement({columns:['x','y'],rows:scan},{chart_type:'line',mapping:{x:'x',y:'y'}});
doc.elements=[el];
const op=lineOrder=>({op:'set_chart_properties',targets:[el.id],properties:{presentation:{plot:{lineOrder}}}});
for(const invalid of ['row',0,{},['input']]) assert.ok(!FigOps.validateAll([op(invalid)],doc).ok);
const spec=FigOps.applyAll(doc,[op('input'),{op:'apply_chart_style',targets:[el.id],style_id:'acs-bold'}]).doc.elements[0].chart;
assert.equal(spec.presentation.plot.lineOrder,'input');
check(paths(spec)[0],scan);
assert.ok(!FigOps.validateAll([{op:'apply_chart_style',targets:[el.id],style:{plot:{lineOrder:'x'}}}],doc).ok);
doc.elements[0].chart.chartType='area';
assert.ok(!FigOps.validateAll([op('input')],doc).ok);
const tpl=bundle.templates.templates.find(t=>t.chart_type==='line'&&!t.characterization);
tpl.chart_overrides={presentation:{plot:{lineOrder:'input'}}};
FigPresets.load(bundle);
tpl.chart_overrides.presentation.plot.lineOrder='bad';
assert.throws(()=>FigPresets.load(bundle),/lineOrder/);
"""
        )


if __name__ == "__main__":
    unittest.main()
