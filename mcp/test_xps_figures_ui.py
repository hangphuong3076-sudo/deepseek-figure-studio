# -*- coding: utf-8 -*-
"""XPS publication panels through the public browser API and real importer/fitter."""
import base64
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIXTURE = HERE / 'fixtures/instruments/vamas_4899130_3rd.vms'


class XpsFiguresBrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_modal_layout import HAS_PLAYWRIGHT, _ViewerServer, _launch_chromium
        if not HAS_PLAYWRIGHT:
            raise unittest.SkipTest('Python Playwright + Chromium/Chrome unavailable')
        from playwright.sync_api import sync_playwright
        cls.temporary = tempfile.TemporaryDirectory(prefix='xps-figures-')
        cls.addClassCleanup(cls.temporary.cleanup)
        # Playwright may run under a different Python without the instrument readers.
        venv_python = HERE.parent / '.venv' / 'Scripts' / 'python.exe'
        cls.server = _ViewerServer(cls.temporary.name,
            python_exe=os.environ.get('FIGURE_TEST_PYTHON',
                str(venv_python) if venv_python.is_file() else sys.executable))
        cls.addClassCleanup(cls.server.stop)
        cls.server.wait_ready()
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = _launch_chromium(cls.pw)
        cls.addClassCleanup(cls.browser.close)

    def page(self):
        context = self.browser.new_context(viewport={'width': 1400, 'height': 1000})
        self.addCleanup(context.close)
        page = context.new_page()
        page.goto(self.server.base)
        page.wait_for_function('() => window.XpsFigures && window.App?.doc && window.PeakFitting')
        return page

    def import_vamas(self, page, number):
        # A trailing newline changes the real source hash while leaving measured values intact.
        payload = {'name': 'sample-%s.vms' % number,
                   'raw': base64.b64encode(FIXTURE.read_bytes() + b'\n' * number).decode('ascii')}
        before = page.evaluate('App.doc.elements.filter(e=>e.chart).map(e=>e.id)')
        page.evaluate(r"""spec => {
          const bytes=Uint8Array.from(atob(spec.raw), c=>c.charCodeAt(0)), transfer=new DataTransfer();
          transfer.items.add(new File([bytes],spec.name,{type:'application/octet-stream'}));
          window.dispatchEvent(new DragEvent('drop',{bubbles:true,cancelable:true,dataTransfer:transfer}));
        }""", payload)
        page.wait_for_selector('.dw-step[data-step="instrument"]:not([hidden])')
        page.locator('[data-wizard-action="next"]').click()
        page.wait_for_selector('.dw-stepbtn-on[data-step-btn="2"]')
        page.locator('.dw-steps [data-step-btn="5"]').click()
        page.locator('[data-wizard-action="create"]').click()
        page.wait_for_function("() => !document.querySelector('.dw-modal')")
        return page.evaluate('(before)=>App.doc.elements.filter(e=>e.chart&&!before.includes(e.id)).map(e=>e.id)', before)

    def test_public_multiregion_fits_figures_si_export_and_single_undo(self):
        page = self.page()
        first = self.import_vamas(page, 1)
        first_charts = page.evaluate('(ids)=>ids.map(id=>FigDoc.get(App.doc,id))', first)
        second = self.import_vamas(page, 2)
        self.assertEqual(len(first), 3)
        self.assertEqual(len(second), 3)
        # The importer may open the second file in a new tab; bring the imported
        # first-file charts into the active composition with their provenance intact.
        page.evaluate(r"""async charts => {
          const missing=charts.filter(e=>!FigDoc.get(App.doc,e.id));
          missing.forEach(e=>{e.parent_id=null;e.style.panelRelative=false;
            e.transform={x:0,y:0,w:120,h:90,rotation:0};});
          if(missing.length)await App.commit(missing.map(element=>({op:'add_element',element})),{label:'Gather imported samples'});
        }""", first_charts)
        ids = first + second
        fitted = page.evaluate(r"""async ids => {
          let count=0;
          for (const id of ids) {
            const el=FigDoc.get(App.doc,id);
            if (!/^c\s*1s/i.test(el.chart.data.source_info.block_label)) continue;
            const controller=PeakFitting.open(id,{prepareOnly:true});
            const result=await controller.prepare(null);
            await App.commit(controller.operations(result),{label:'Public C1s fit'});
            count++;
          }
          return count;
        }""", ids)
        self.assertEqual(fitted, 2)
        # The public VAMAS fixture contains three narrow spectra, no survey.
        # Assemble a declared test survey from those measured blocks; no synthetic fit is used.
        survey_ids = page.evaluate(r"""async groups => {
          const operations=[], ids=[];
          for (const group of groups) {
            const sources=group.map(id=>FigDoc.get(App.doc,id));
            const survey=JSON.parse(JSON.stringify(sources[0]));
            survey.id=FigDoc.uid('test-survey');survey.parent_id=null;survey.children=[];
            survey.style={};survey.transform={x:0,y:0,w:180,h:100,rotation:0};
            const rows=sources.flatMap(el=>{
              const c=el.chart,d=c.data.inline,xi=d.columns.indexOf(c.mapping.x),yi=d.columns.indexOf(c.mapping.y);
              const shift=c.data.source_info.instrument.charge_correction?.shift||0;
              return d.rows.map(row=>[row[xi]-shift,row[yi]]);
            });
            survey.name='Survey (assembled test fixture)';
            const source=survey.chart.data.source_info;
            source.block_label='Survey';source.test_fixture='assembled measured narrow blocks, not an acquired survey';
            source.elements={confirmed:['C','O']};delete source.instrument.charge_correction;
            survey.chart.data.inline={columns:['BE','Intensity'],rows};
            survey.chart.mapping={x:'BE',y:'Intensity'};survey.chart.characterization={technique:'XPS',x_reverse:true,curves:[]};
            delete survey.chart.fit;survey.chart.presentation={version:1};
            ids.push(survey.id);operations.push({op:'add_element',element:survey});
          }
          await App.commit(operations,{label:'Declared test surveys'});return ids;
        }""", [first, second])
        original = page.evaluate('JSON.stringify(App.doc.elements)')
        canvas = page.evaluate('App.doc.canvas')
        history = page.evaluate('App.doc.history.length')
        page.evaluate('(ids)=>App.select(ids)', ids)
        page.locator('#btn-compose').click()
        self.assertTrue(page.locator('[data-xps-figures="1"]').is_visible())
        page.locator('.compose-modal .ui-modal-close').click()
        result = page.evaluate('ids=>XpsFigures.build({chartIds:ids,residual:true,includeSurvey:true})', ids + survey_ids)
        figures = result['figures']
        self.assertEqual([f['kind'] for f in figures].count('survey'), 1)
        self.assertEqual([f['kind'] for f in figures].count('region'), 3)
        self.assertEqual([f['kind'] for f in figures].count('si'), 3)
        self.assertEqual(page.evaluate('App.doc.history.length'), history + 1)
        self.assertEqual(page.evaluate('(n)=>JSON.stringify(App.doc.elements.slice(0,n))', len(json.loads(original))), original)
        for figure in figures:
            rendered = page.evaluate(r"""id => {
              const p=FigDoc.get(App.doc,id), charts=FigDoc.descendants(App.doc,id).filter(e=>e.chart);
              const svg=FigExport.toSVGString(App.doc,{panel_id:id});
              const parsed=new DOMParser().parseFromString(svg,'image/svg+xml');
              const viewbox=parsed.documentElement.getAttribute('viewBox').split(/\s+/).map(Number);
              const labels=[...parsed.querySelectorAll('text')].filter(t=>/^\([ab]\) sample-/.test(t.textContent));
              const mount=document.createElement('div');mount.style.cssText='position:absolute;left:-10000px';
              mount.innerHTML=svg;document.body.appendChild(mount);
              const peaks=[...mount.querySelectorAll('text[data-chart-part="peak"]')].map(t=>{
                const r=t.getBoundingClientRect();return {x:r.x,y:r.y,right:r.right,bottom:r.bottom};});
              const peaksOverlap=peaks.some((a,i)=>peaks.slice(i+1).some(b=>
                a.x<b.right && b.x<a.right && a.y<b.bottom && b.y<a.bottom));mount.remove();
              return {layout:p.panelLayout, charts, svg, peaksOverlap, visibleLabels:labels.every(t=>
                +t.getAttribute('y')-parseFloat(t.getAttribute('font-size'))>=viewbox[1] &&
                +t.getAttribute('y')<=viewbox[1]+viewbox[3])};
            }""", figure['id'])
            svg = rendered['svg']
            self.assertEqual(svg.count('data-shared-legend="true"'), 1)
            self.assertNotIn('data-legend-pos=', svg)
            self.assertNotIn('data-render="placeholder"', svg)
            self.assertTrue(rendered['visibleLabels'], 'Panel export must include the first-row labels')
            if figure['kind'] == 'survey':
                self.assertFalse(rendered['peaksOverlap'], 'Confirmed-element labels must not overlap')
                annotations = rendered['charts'][0]['chart']['characterization']['peak_annotations']
                self.assertEqual({a['label'] for a in annotations}, {'C 1s', 'O 1s', 'N 1s'})
                self.assertEqual(len(annotations), 3)
                self.assertIn('C 1s', svg)
                self.assertIn('O 1s', svg)
                continue
            self.assertEqual((rendered['layout']['rows'], rendered['layout']['cols']), (1, 2))
            charts = rendered['charts']
            self.assertEqual(len(charts), 2)
            self.assertEqual(charts[0]['chart']['axes']['yMin'], charts[1]['chart']['axes']['yMin'])
            self.assertEqual(charts[0]['chart']['axes']['yMax'], charts[1]['chart']['axes']['yMax'])
            for el in charts:
                c = el['chart']
                self.assertTrue(c['characterization']['x_reverse'])
                self.assertEqual(c['presentation']['legend']['position'], 'none')
                self.assertEqual(el['style']['fontFamily'], 'Arial')
                self.assertEqual(el['style']['fontSizePt'], 8)
                colors = [c['presentation']['series']['curve|component|s:' + cu['column']]['stroke']
                          for cu in c['characterization'].get('curves', []) if cu['role'] == 'component']
                self.assertEqual(len(colors), len(set(colors)), 'Components must have distinct colors')
                if c.get('fit') and figure['kind'] == 'si':
                    self.assertIn('data-chart-part="residual-zero"', svg)
                    ri = c['data']['inline']['columns'].index('Residual')
                    minimum = min(r[ri] + c['fit']['residual_offset'] for r in c['data']['inline']['rows'] if r[ri] is not None)
                    self.assertLess(c['axes']['yMin'], minimum)
                else:
                    self.assertNotIn('residual_offset', c.get('fit', {}))
            if figure['kind'] == 'region':
                self.assertNotIn('data-chart-part="residual-zero"', svg)
            self.assertIn('(a) sample-1', svg)
            self.assertIn('(b) sample-2', svg)
        page.locator('#btn-undo').click()
        page.wait_for_function('(n)=>App.doc.elements.length===n', arg=len(json.loads(original)))
        self.assertEqual(page.evaluate('JSON.stringify(App.doc.elements)'), original)
        self.assertEqual(page.evaluate('App.doc.canvas'), canvas)

    def test_survey_unique_orbitals_subset_labels_and_compact_peak_layout(self):
        page = self.page()
        result = page.evaluate(r"""async () => {
          const operations=[];
          for (let i=1;i<=4;i++) {
            const name=String(i).padStart(2,'0'), confirmed=i===1?['C','O','Ca']:['C','O','Ca','K'];
            const rows=Array.from({length:1201},(_,x)=>[x,100+30*i+
              [[285,300],[295,260],[347,400],[531,650]].reduce((sum,[center,height])=>
                sum+height*Math.exp(-(((x-center)/2)**2)),0)]);
            operations.push({op:'add_element',element:{id:'survey-'+name,type:'chart',name:'Survey',parent_id:null,children:[],z:i,
              transform:{x:0,y:0,w:180,h:135,rotation:0},style:{},chart:{chartType:'line',mapping:{x:'BE',y:'Intensity'},axes:{},
                characterization:{technique:'XPS',curves:[]},data:{inline:{columns:['BE','Intensity'],rows},source_info:{
                  sha256:String(i).padStart(64,'0'),file_name:name+'.vms',block_label:'Survey',elements:{confirmed}}}}}});
          }
          await App.commit(operations);
          const result=await XpsFigures.build({chartIds:operations.map(o=>o.element.id),includeSurvey:true});
          const c=FigDoc.descendants(App.doc,result.figures[0].id).find(e=>e.chart).chart;
          return {panel:result.figures[0].id,annotations:c.characterization.peak_annotations,
            expectedCount:new Set(operations.flatMap(o=>o.element.chart.data.source_info.elements.confirmed)).size,
            maximum:Math.max(...c.data.inline.rows.map(r=>r[1])),upper:c.axes.yMax};
        }""")
        labels = [a['label'] for a in result['annotations']]
        self.assertEqual(len(labels), result['expectedCount'])
        self.assertEqual(set(labels), {'C 1s', 'O 1s', 'Ca 2p', 'K 2p (02–04)'})
        self.assertGreater(result['upper'], result['maximum'])
        self.assertLessEqual(result['upper'], result['maximum'] * 1.3)
        for dpi in (96, 300):
            with self.subTest(dpi=dpi):
                geometry = page.evaluate(r"""({id,dpi}) => {
                  const mount=document.createElement('div');mount.style.cssText='position:absolute;left:-10000px';
                  const doc=JSON.parse(JSON.stringify(App.doc));doc.canvas.dpi=dpi;
                  mount.innerHTML=FigExport.toSVGString(doc,{panel_id:id});document.body.appendChild(mount);
                  const texts=[...mount.querySelectorAll('text[data-chart-part="peak"]')];
                  const boxes=texts.map(t=>t.getBoundingClientRect());
                  const overlap=boxes.some((a,i)=>boxes.slice(i+1).some(b=>
                    a.left<b.right&&b.left<a.right&&a.top<b.bottom&&b.top<a.bottom));
                  const curves=[...mount.querySelectorAll('polyline[data-chart-part="series"]')].map(el=>
                    [...el.points].map(p=>new DOMPoint(p.x,p.y).matrixTransform(el.getScreenCTM())));
                  const touchesCurve=boxes.some(box=>curves.some(points=>points.some((b,i)=>{
                    if(!i)return false;const a=points[i-1];
                    const left=Math.max(box.left,Math.min(a.x,b.x)),right=Math.min(box.right,Math.max(a.x,b.x));
                    if(left>right)return false;
                    const y=x=>a.y+(b.y-a.y)*(x-a.x)/(b.x-a.x||1);
                    return Math.min(y(left),y(right))<=box.bottom;
                  })));
                  const legend=mount.querySelector('[data-shared-legend="true"]');
                  const legendBelow=legend.getBoundingClientRect().top>Math.max(...boxes.map(b=>b.bottom));
                  const bounds=mount.querySelector('svg').getBoundingClientRect();
                  const visible=boxes.every(b=>b.top>=bounds.top&&b.bottom<=bounds.bottom&&b.left>=bounds.left&&b.right<=bounds.right);
                  const legendText=legend.textContent;mount.remove();
                  return {count:texts.length,overlap,touchesCurve,legendBelow,legendText,visible,curves:curves.length};
                }""", {'id': result['panel'], 'dpi': dpi})
                self.assertEqual(geometry['count'], result['expectedCount'])
                self.assertFalse(geometry['overlap'], 'Element label bounding boxes must not overlap')
                self.assertEqual(geometry['curves'], 4)
                self.assertFalse(geometry['touchesCurve'], 'Labels must clear the top spectrum across their full width')
                self.assertTrue(geometry['visible'])
                self.assertTrue(geometry['legendBelow'])
                for name in ('01', '02', '03', '04'):
                    self.assertIn(name, geometry['legendText'])

    def test_o1s_english_chinese_threshold_provenance_and_fallback(self):
        page = self.page()
        ids = self.import_vamas(page, 1)
        result = page.evaluate(r"""async ids => {
          const id=ids.find(id=>/^o\s*1s/i.test(FigDoc.get(App.doc,id).chart.data.source_info.block_label));
          const controller=PeakFitting.open(id,{prepareOnly:true});
          await App.commit(controller.operations(await controller.prepare(null)));
          const source=FigDoc.get(App.doc,id), c=source.chart;
          // Exercise zero, the exact cutoff, and just above it with real fitted curves.
          c.fit.components.forEach((item,i)=>{item.area_percent=[0,0.05,0.051,99.899][i];});
          const original=JSON.stringify(source);
          async function build(language) {
            const result=await XpsFigures.build({chartIds:[id],includeSurvey:false,residual:true,...(language?{language}:{})});
            return {warnings:result.warnings, figures:result.figures.map(f=>{
              const chart=FigDoc.descendants(App.doc,f.id).find(e=>e.chart).chart;
              const svg=FigExport.toSVGString(App.doc,{panel_id:f.id});
              const dom=new DOMParser().parseFromString(svg,'image/svg+xml');
              return {legend:dom.querySelector('[data-shared-legend="true"]').textContent,
                curves:chart.characterization.curves.filter(c=>c.role==='component').map(c=>c.label),
                provenance:chart.data.source_info.xps_figures};
            })};
          }
          const en=await build(), zh=await build('zh');
          const unchanged=original===JSON.stringify(FigDoc.get(App.doc,id));
          const refs=FigPresets.peakReferences().templates.filter(t=>t.technique==='xps');
          const labels=refs.flatMap(t=>(t.components||[]).map(c=>c.label_en));
          const current=FigDoc.get(App.doc,id).chart;
          const item=current.fit.components[2], old='Component: '+item.label;
          item.label='Custom peak';
          const column='Component: '+item.label;
          current.data.inline.columns[current.data.inline.columns.indexOf(old)]=column;
          current.characterization.curves.find(c=>c.column===old).column=column;
          const fallback=await build();
          return {en,zh,unchanged,labels,fallback};
        }""", ids)
        self.assertTrue(result['unchanged'])
        self.assertTrue(all(result['labels']))
        for label in result['labels']:
            self.assertNotRegex(label, r'[\u3400-\u9fff]')
        self.assertEqual(result['en']['warnings'], [])
        for figure in result['en']['figures']:
            self.assertNotRegex(figure['legend'], r'[\u3400-\u9fff]')
            self.assertNotIn('Lattice O', figure['legend'])
            self.assertNotIn('OH / defect O / C=O', figure['legend'])
            self.assertIn('C–O', figure['legend'])
            self.assertIn('Adsorbed H₂O', figure['legend'])
            self.assertEqual(len(figure['curves']), 4, 'Legend filtering must preserve fitted curves')
            self.assertEqual(figure['provenance']['legend_min_area_pct'], 0.05)
            self.assertEqual([c['area_percent'] for c in figure['provenance']['legend_omitted']], [0, 0.05])
        for figure in result['zh']['figures']:
            self.assertIn('吸附水', figure['legend'])
            self.assertIn('晶格氧 (M–O)', figure['curves'])
        self.assertEqual(result['fallback']['warnings'], ['Missing label_en: Custom peak'])
        self.assertIn('Custom peak', result['fallback']['figures'][0]['legend'])

    def test_layouts_unfitted_and_invalid_input_are_atomic(self):
        page = self.page()
        result = page.evaluate(r"""async () => {
          const operations=[];
          for(let i=0;i<9;i++) operations.push({op:'add_element',element:{
            id:'layout-source-'+i,type:'chart',name:'C1s',parent_id:null,children:[],z:i,
            transform:{x:0,y:0,w:120,h:90,rotation:0},style:{},chart:{chartType:'line',
              mapping:{x:'BE',y:'Intensity'},axes:{},characterization:{technique:'XPS',curves:[]},
              data:{inline:{columns:['BE','Intensity'],rows:[[280,1],[285,3],[290,2]]},
                source_info:{sha256:String(i+1).padStart(64,'0'),file_name:'s'+i+'.vms',block_label:'C1s'}}}}});
          await App.commit(operations);const layouts=[];
          for(let n=1;n<=9;n++){
            const result=await XpsFigures.build({chartIds:operations.slice(0,n).map(o=>o.element.id),includeSurvey:false});
            const p=FigDoc.get(App.doc,result.figures[0].id);
            layouts.push([p.panelLayout.rows,p.panelLayout.cols]);
          }
          const before=JSON.stringify(App.doc);let rejected=false;
          try{await XpsFigures.build({chartIds:['missing']});}catch(_){rejected=true;}
          return {layouts,rejected,unchanged:before===JSON.stringify(App.doc)};
        }""")
        self.assertEqual(result['layouts'], [[1,1],[1,2],[1,3],[2,2],[2,3],[2,3],[3,3],[3,3],[3,3]])
        self.assertTrue(result['rejected'] and result['unchanged'])


if __name__ == '__main__':
    unittest.main()
