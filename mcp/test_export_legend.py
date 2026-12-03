# -*- coding: utf-8 -*-
"""Workbench adapter regressions: shared legends survive caches; PNG records DPI."""
import io
import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent

FIXTURE_JS = r"""
function sharedDoc() {
  const doc = FigDoc.create({width_mm:180,height_mm:145,dpi:150});
  const panel = {id:'grid',type:'panel',name:'2x2',parent_id:null,children:[],z:1,
    transform:{x:5,y:5,w:170,h:135,rotation:0},style:{},
    panelLayout:{cols:2,rows:2,gap_mm:4,padding_mm:0,sharedLegend:true}};
  const elements = [panel];
  for (let i=0;i<4;i++) {
    const id='chart-'+i; panel.children.push(id);
    elements.push({id,type:'chart',name:id,parent_id:'grid',children:[],z:i+2,
      transform:{x:0,y:0,w:1,h:1,rotation:0},style:{},
      chart:{chartType:'line_multi',legend:'inside-tl',
        data:{inline:{columns:['x','Shared signal','Other signal'],rows:[[1,2+i,1],[2,4+i,2],[3,3+i,1]]}},
        mapping:{x:'x',ys:['Shared signal','Other signal']},axes:{},
        presentation:{version:1,legend:{position:'inside-tl'}}}});
  }
  return FigOps.applyAll(doc, elements.map(element=>({op:'add_element',element}))
    .concat([{op:'panel_layout',targets:['grid'],panel:panel.panelLayout}])).doc;
}
"""

PRELUDE = r"""
const fs=require('fs');
for(const f of ['figdoc','ops','palette','presets','data','render','export']) require('./lib/'+f+'.js');
FigPresets.load(Object.fromEntries(['journals','templates','palettes','styles'].map(
  f=>[f,JSON.parse(fs.readFileSync('../presets/'+f+'.json','utf8'))])));
""" + FIXTURE_JS


class SharedLegendCacheTest(unittest.TestCase):
    def test_workbench_cold_warm_and_backend_cache(self):
        script = PRELUDE + r"""
const assert=require('assert');
let renders=0;
const native=FigData.renderChartSVG;
FigData.renderChartSVG=function(spec,opts){renders++;return native(spec,opts);};
require('./viewer_static/app/chart-render.js');
const doc=sharedDoc(), before=JSON.stringify(doc);
function check(svg) {
  for (const label of ['Shared signal','Other signal']) {
    assert.strictEqual(svg.split('>'+label+'</text>').length-1,1);
  }
  assert.strictEqual((svg.match(/data-shared-legend="true"/g)||[]).length,1);
  assert.ok(!svg.includes('data-legend-pos='),'child legends must be hidden');
}
const cold=FigExport.toSVGString(doc); check(cold);
const count=renders, warm=FigExport.toSVGString(JSON.parse(JSON.stringify(doc)));
check(warm); assert.strictEqual(cold,warm); assert.strictEqual(renders,count,'must hit cache');
// A fragment first rendered without capture must still supply a later shared legend.
const spec=Object.assign({},doc.elements[1].chart,{axes:{xLabel:'primed'}});
spec.presentation={version:1,legend:{position:'none'}};
const opts={width_mm:60,height_mm:40,dpi:150};
FigData.renderChartSVG(spec,opts);
const capture={}; FigData.renderChartSVG(spec,Object.assign({},opts,{legendCapture:capture}));
assert.ok(capture.items.some(x=>x.label==='Shared signal'));
// A resolved backend fragment must not swallow the local legend metadata.
global.Backend={available:true,renderChart:async()=>({svg:'<svg data-backend="true"><path d="M0 0L1 1"/></svg>'})};
(async()=>{
  const pending=FigExport.toSVGString(doc); check(pending);
  await new Promise(resolve=>setImmediate(resolve));
  const backend=FigExport.toSVGString(doc); check(backend);
  assert.ok(backend.includes('data-backend="true"'));
  assert.strictEqual(backend,FigExport.toSVGString(doc));
  assert.strictEqual(before,JSON.stringify(doc),'rendering must not mutate the document');
  console.log(JSON.stringify({ok:true,renders}));
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
        proc = subprocess.run(['node', '-e', script], cwd=HERE, capture_output=True,
                              encoding='utf-8', timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(json.loads(proc.stdout)['ok'])


class WorkbenchExportBrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_modal_layout import HAS_PLAYWRIGHT, _ViewerServer, _launch_chromium
        if not HAS_PLAYWRIGHT:
            raise unittest.SkipTest('Python playwright + Chromium/Chrome unavailable')
        from playwright.sync_api import sync_playwright
        cls.temporary = tempfile.TemporaryDirectory(prefix='figure-export-legend-')
        cls.server = _ViewerServer(cls.temporary.name,
                                   python_exe=os.environ.get('FIGURE_TEST_PYTHON', sys.executable))
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.addClassCleanup(cls.server.stop)
        cls.server.wait_ready()
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = _launch_chromium(cls.pw)
        cls.addClassCleanup(cls.browser.close)

    def test_dialog_defaults_to_only_one_selected_chart_with_readable_scope(self):
        context = self.browser.new_context()
        self.addCleanup(context.close)
        page = context.new_page()
        page.goto(self.server.base)
        page.wait_for_function('() => window.App?.doc && window.Exporter')
        page.evaluate("async () => {" + FIXTURE_JS + r"""
          const d=sharedDoc();
          d.elements.find(e=>e.id==='chart-0').chart.title='TIC 叠图';
          await App.publishDoc(d);
        }""")
        for selection, expected in [([], 'canvas'), (['chart-0'], 'panel'),
                                    (['chart-0', 'chart-1'], 'canvas'),
                                    (['grid'], 'canvas'), (['missing'], 'canvas')]:
            page.evaluate('(ids) => App.select(ids)', selection)
            page.locator('#btn-export').click()
            dialog = page.locator('[data-export-dialog]')
            scope = dialog.locator('select').first
            self.assertEqual(scope.input_value(), expected,
                             str(page.evaluate('({selected:App.selection(), elements:App.doc.elements.map(e=>[e.id,e.type])})')))
            text = dialog.inner_text()
            self.assertNotIn('panel/chart', text)
            self.assertNotIn('chart-0', text)
            if expected == 'panel':
                self.assertIn('已选图表：TIC 叠图', text)
                self.assertNotIn('chart-0', dialog.locator('input[type="text"]').input_value())
                scope.select_option('canvas')
                self.assertIn('将导出整个画布', dialog.inner_text())
            page.keyboard.press('Escape')

    def test_screen_svg_png_pdf_share_legend_and_png_dpi(self):
        from PIL import Image
        context = self.browser.new_context()
        self.addCleanup(context.close)
        page = context.new_page()
        page.goto(self.server.base)
        page.wait_for_function('() => window.App?.doc && window.FigExport && window.Editor')
        page.evaluate("async () => {" + FIXTURE_JS + "\n const d=sharedDoc(); await App.commit([{op:'set_canvas',canvas:d.canvas}].concat(d.elements.map(element=>({op:'add_element',element})))); }")
        page.wait_for_selector('#stage [data-shared-legend="true"]')
        self.assertEqual(page.locator('#stage [data-shared-legend="true"] text', has_text='Shared signal').count(), 1)
        svgs = page.evaluate('() => [FigExport.toSVGString(App.doc),FigExport.toSVGString(App.doc)]')
        self.assertEqual(svgs[0], svgs[1])
        self.assertEqual(svgs[0].count('>Shared signal</text>'), 1)
        self.assertNotIn('data-legend-pos=', svgs[0])
        # Compare the actual raster pixels against the same SVG rendered at the selected DPI.
        for dpi in (96, 300):
            with self.subTest(dpi=dpi):
                result = page.evaluate(r"""async dpi => {
                  const blob=await FigExport.toRasterBlob(App.doc,{format:'png',dpi});
                  const url=URL.createObjectURL(FigExport.toSVGBlob(App.doc));
                  const image=new Image(); image.src=url; await image.decode();
                  const canvas=document.createElement('canvas');
                  canvas.width=Math.ceil(App.doc.canvas.width_mm*dpi/25.4);
                  canvas.height=Math.ceil(App.doc.canvas.height_mm*dpi/25.4);
                  const ctx=canvas.getContext('2d');ctx.fillStyle='#fff';
                  ctx.fillRect(0,0,canvas.width,canvas.height);ctx.drawImage(image,0,0,canvas.width,canvas.height);
                  URL.revokeObjectURL(url);
                  const exported=await createImageBitmap(blob);
                  const other=document.createElement('canvas');other.width=canvas.width;other.height=canvas.height;
                  other.getContext('2d').drawImage(exported,0,0);
                  const a=ctx.getImageData(0,0,canvas.width,canvas.height).data;
                  const b=other.getContext('2d').getImageData(0,0,canvas.width,canvas.height).data;
                  return {bytes:Array.from(new Uint8Array(await blob.arrayBuffer())),
                    samePixels:a.every((v,i)=>v===b[i])};
                }""", dpi)
                self.assertTrue(result['samePixels'])
                raw = bytes(result['bytes'])
                chunks, pos = [], 8
                while pos < len(raw):
                    size = struct.unpack_from('>I', raw, pos)[0]
                    kind, data = raw[pos+4:pos+8], raw[pos+8:pos+8+size]
                    self.assertEqual(zlib.crc32(kind+data), struct.unpack_from('>I', raw, pos+8+size)[0])
                    if kind == b'pHYs':
                        chunks.append(struct.unpack('>IIB', data))
                    pos += size + 12
                self.assertEqual(chunks, [(round(dpi/0.0254), round(dpi/0.0254), 1)])
                image = Image.open(io.BytesIO(raw))
                self.assertEqual(image.size, (math.ceil(180*dpi/25.4), math.ceil(145*dpi/25.4)))
                self.assertAlmostEqual(image.info['dpi'][0], dpi, delta=0.02)
                # The reserved legend strip must contain ink in PNG and PDF alike.
                strip = (0, round(130*dpi/25.4), image.width, round(140*dpi/25.4))
                self.assertLess(min(image.convert('RGB').crop(strip).getextrema()[0]), 100)
        pdf = bytes(page.evaluate('async () => Array.from(new Uint8Array(await (await FigExport.toPDFBlob(App.doc,{dpi:96})).arrayBuffer()))'))
        import pypdfium2
        document = pypdfium2.PdfDocument(pdf)
        try:
            image = document[0].render(scale=96/72).to_pil().convert('RGB')
            strip = (0, round(130*96/25.4), image.width, round(140*96/25.4))
            self.assertLess(min(image.crop(strip).getextrema()[0]), 100)
        finally:
            document.close()


if __name__ == '__main__':
    unittest.main()
