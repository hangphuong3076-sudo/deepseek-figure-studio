"""test_ai_assist.py — H2：实际渲染样式摘要 + 对话修改方案 + apply_template 画布

node 内核直跑；模型请求一律用 global.fetch 桩，绝不请求真实模型。
"""
import json
import os
import subprocess
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent

ROWS = [["A", 1, 10.5], ["A", 2, 20.25], ["B", 1, 15.0], ["B", 2, 25.75]]
DATA = {"columns": ["grp", "x", "y"], "rows": ROWS}


def node_json(script, timeout=60):
    env = dict(os.environ)
    env.pop("DEEPSEEK_API_KEY", None)
    proc = subprocess.run(["node", "-e", script], cwd=str(HERE), capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=timeout,
                          env=env)
    if proc.returncode:
        raise AssertionError((proc.stdout or "") + "\n" + (proc.stderr or ""))
    return json.loads(proc.stdout.strip().splitlines()[-1])


# 预载内核 + 建一个 120x90 文档 + 一个 scatter chart（chart-x1）
PRESETS_LOAD = (
    "const fs=require('fs');\n"
    "FigPresets.load({journals:JSON.parse(fs.readFileSync('../presets/journals.json','utf8')),"
    "templates:JSON.parse(fs.readFileSync('../presets/templates.json','utf8')),"
    "palettes:JSON.parse(fs.readFileSync('../presets/palettes.json','utf8'))});\n"
)

PRELUDE = (
    "require('./lib/figdoc.js');require('./lib/ops.js');require('./lib/ai.js');"
    "require('./lib/presets.js');require('./lib/data.js');require('./lib/palette.js');\n"
    + PRESETS_LOAD +
    "var doc=FigDoc.create({width_mm:120,height_mm:90});\n"
    "var el=FigData.makeChartElement(%s,{chart_type:'scatter',mapping:{x:'x',y:'y',color:'grp'}});\n"
    "el.id='chart-x1';el.name='(a)';el.transform={x:10,y:10,w:100,h:70,rotation:0};\n"
    "doc=FigOps.applyAll(doc,[{op:'add_element',element:el}],{label:'t'}).doc;\n"
    "var chart=FigDoc.get(doc,'chart-x1');\n" % json.dumps(DATA)
)


class DescribeChartStyle(unittest.TestCase):
    def test_defaults_and_overrides(self):
        out = node_json(PRELUDE + """
var d0=FigData.describeChartStyle(chart.chart||chart,{});
chart.chart.presentation={version:1,plot:{frame:'box',axisWidthPt:1.5},series:{}};
chart.chart.presentation.series['color|grp|s:A']={stroke:'#ff0000'};
var d1=FigData.describeChartStyle(chart.chart||chart,{});
console.log(JSON.stringify({d0:d0,d1:d1}));
""")
        d0, d1 = out["d0"], out["d1"]
        self.assertEqual(d0["chartType"], "scatter")
        self.assertEqual(d0["axis"]["widthPt"], 0.75)
        self.assertEqual(d0["axis"]["tickLengthPt"], 3)
        self.assertEqual(d0["axis"]["tickDirection"], "in")
        self.assertEqual(d0["axis"]["frame"], "box")
        self.assertFalse(d0["axis"]["gridlines"])
        self.assertEqual(d0["marks"]["markerSizePt"], 4.5)
        self.assertEqual(d0["font"]["tickPt"]["x"], 7)
        self.assertAlmostEqual(d0["font"]["axisTitlePt"]["x"], 8.05, places=2)
        self.assertEqual(d0["legend"]["position"], "right")
        self.assertTrue(len(d0["series"]) >= 1)
        self.assertEqual(d0["overrides"]["points"], 0)
        # 覆盖生效
        self.assertEqual(d1["axis"]["frame"], "box")
        self.assertEqual(d1["axis"]["widthPt"], 1.5)
        a = [s for s in d1["series"] if s.get("label") == "A"]
        self.assertTrue(a and a[0]["color"].lower() == "#ff0000")

    def test_no_raw_data_leak(self):
        out = node_json(PRELUDE + """
var d=FigData.describeChartStyle(chart.chart||chart,{});
console.log(JSON.stringify({hasSentinel:JSON.stringify(d).indexOf('25.75')>=0||JSON.stringify(d).indexOf('10.5')>=0}));
""")
        self.assertFalse(out["hasSentinel"], "样式摘要不得包含原始数据值")


class BuildAssistMessages(unittest.TestCase):
    def test_empty_chart_slot_is_not_described_as_a_series(self):
        out = node_json(PRELUDE + """
var emptyDoc = FigDoc.create();
emptyDoc.elements = [{id:'slot-1',type:'chart',style:{stroke:'#E64B35'},chart:{
  mapping:{x:'x',y:'y'},data:{inline:{columns:['x','y'],rows:[]}}
}}];
var assist=FigAI.buildAssistMessages({doc:emptyDoc,instruction:'把红色曲线改黑'})[0].content;
var review=FigAI.buildReviewMessages({doc:emptyDoc})[0].content;
function slotLine(text) {
  return text.split('\\n').filter(function(line){return line.indexOf('### slot-1')===0;})[0]||'';
}
console.log(JSON.stringify({assistLine:slotLine(assist),reviewLine:slotLine(review),
  fakeSeries:(assist+review).indexOf('series||n:undefined')>=0}));
""")
        expected = "### slot-1（空图位：尚未放入图表，没有曲线、数据或系列；不要对它改系列样式）"
        self.assertEqual(out["assistLine"], expected)
        self.assertEqual(out["reviewLine"], expected)
        self.assertFalse(out["fakeSeries"])

    def test_element_table_shows_non_chart_colors_and_text_size(self):
        out = node_json(PRELUDE + """
var tableDoc=FigDoc.create();
var chartEl=JSON.parse(JSON.stringify(chart));
chartEl.style={stroke:'#0000FF',fill:'#EEEEEE'};
tableDoc.elements=[
  {id:'curve-red',type:'line',name:'红线',transform:{x:1,y:2,w:20,h:3},
    style:{stroke:'#FF0000',fill:'none',strokeWidthPt:0.75}},
  {id:'title',type:'text',name:'标题',text:'图题',transform:{x:2,y:2,w:20,h:5},
    style:{stroke:'none',fill:'#00AA00',fontSizePt:18,fontWeight:'bold'}},
  chartEl
];
var prompt=FigAI.buildAssistMessages({doc:tableDoc,instruction:'改颜色和字号'})[0].content;
var start=prompt.indexOf('| id | type | name | bbox_mm(x,y,w,h) | text/说明 |');
var end=prompt.indexOf('\\n\\n',start);
var table=prompt.slice(start,end);
var rows=table.split('\\n');
console.log(JSON.stringify({header:rows[0],line:rows.filter(x=>x.indexOf('| curve-red |')===0)[0],
  text:rows.filter(x=>x.indexOf('| title |')===0)[0],
  chart:rows.filter(x=>x.indexOf('| chart-x1 |')===0)[0]}));
""")
        self.assertEqual(out["header"], "| id | type | name | bbox_mm(x,y,w,h) | text/说明 |")
        self.assertIn("描边 #FF0000", out["line"])
        self.assertIn("描边 0.75pt", out["line"])
        self.assertNotIn("填充 none", out["line"])
        self.assertIn("填充 #00AA00", out["text"])
        self.assertIn("字号 18pt", out["text"])
        self.assertIn("粗体", out["text"])
        self.assertNotIn("描边 #0000FF", out["chart"])
        self.assertNotIn("填充 #EEEEEE", out["chart"])

    def test_svg_stroke_width_in_assistant_and_export(self):
        out = node_json(PRELUDE + """
require('./lib/render.js');
var transform={x:0,y:0,w:12,h:3,rotation:0};
var svgDoc=FigDoc.create();
svgDoc.elements=['line','path','text'].map((type,i)=>({
  id:'svg-el-'+i,type,transform:{...transform},style:{stroke:'#111111'},
  ...(type==='path'?{pathData:'M0 0 L12 3'}:type==='text'?{text:'axis'}:{})
}));
svgDoc.anchors=[{id:'tick-anchor',label:'刻度',element_ids:['svg-el-0','svg-el-2']}];
var prompt=FigAI.buildAssistMessages({doc:svgDoc,instruction:'修改刻度线宽'})[0].content;
var ops=FigAI.fallbackOps({doc:svgDoc,instruction:'把 @tick-anchor 的线宽改为 0.6pt'}).ops;
var edited=FigOps.applyAll(svgDoc,ops).doc;
var svg=FigRender.toSVG(edited,{});
console.log(JSON.stringify({prompt:prompt.includes('"strokeWidthPt":0.6'),ops,
  exported:/data-fig-id="svg-el-0"[^>]*stroke-width="0.212"/.test(svg),
  other:edited.elements.slice(1).map(e=>e.style.strokeWidthPt)}));
""")
        self.assertTrue(out["prompt"])
        self.assertEqual(out["ops"][0]["targets"], ["svg-el-0"])
        self.assertEqual(out["ops"][0]["style"], {"strokeWidthPt": 0.6})
        self.assertTrue(out["exported"])
        self.assertEqual(out["other"], [None, None])

    def test_prompt_and_context(self):
        out = node_json(PRELUDE + """
doc.elements[0].chart.data.source_info={
  instrument:{format_id:'vamas',technique:'xps'},
  block_label:'C 1s',
  acquisition:{pass_energy:{value:20,unit:'eV'}}
};
var msgs=FigAI.buildAssistMessages({doc:doc,instruction:'把点改蓝',anchors:[],selection:[],
  history:[{role:'user',content:'hi'},{role:'assistant',content:'hello'}],
  chartPart:{chartId:'chart-x1',part:'point',pointKey:'pt|0|abc',seriesKey:'k1'},
  checks:[{code:'X',message:'m',element_id:'chart-x1'}],journalProfile:{name:'P',width_mm:89}});
var sys=msgs[0].content;
console.log(JSON.stringify({n:msgs.length,
hasPrompt:sys.indexOf('科研绘图编辑器里的助手')>=0,
hasEvaluationRule:sys.indexOf('适不适合/够不够好/有没有问题/能不能投某刊')>=0&&sys.indexOf('末尾询问是否需要生成修改方案')>=0,
hasStyle:sys.indexOf('当前实际渲染样式')>=0,
hasAmbiguityRule:sys.indexOf('候选项（元素 id')>=0&&sys.indexOf('请用户用锚点标记')>=0,
hasTickDir:sys.indexOf('"tickDirection":"in"')>=0,
hasPart:sys.indexOf('pt|0|abc')>=0,
hasCheck:sys.indexOf('[X] m（chart-x1）')>=0,
hasInstrumentLine:sys.indexOf('仪器数据：XPS，C 1s，通能 20 eV')>=0,
noData:sys.indexOf('25.75')<0&&sys.indexOf('10.5')<0,
hasHist:msgs.some(function(m){return m.content==='hello';}),
lastUser:msgs[msgs.length-1].content}));
""")
        self.assertGreaterEqual(out["n"], 3)
        for k in ("hasPrompt", "hasEvaluationRule", "hasStyle", "hasAmbiguityRule", "hasTickDir", "hasPart", "hasCheck", "hasInstrumentLine", "noData", "hasHist"):
            self.assertTrue(out[k], k)
        self.assertEqual(out["lastUser"], "把点改蓝")


class RequestAssist(unittest.TestCase):
    def _run(self, responses, configure=True):
        # responses: list of {status, json} or raw text; returns {calls, result|error}
        setup = PRELUDE
        if configure:
            setup += "FigAI.config({apiKey:'k',baseUrl:'http://x'});\n"
        setup += "var __calls=[];var __responses=%s;\n" % json.dumps(responses)
        setup += """
global.fetch=function(url,opts){__calls.push({url:url,body:opts&&opts.body?JSON.parse(opts.body):null});
  var r=__responses[__calls.length-1]||__responses[__responses.length-1];
  if(r.status&&r.status>=400)return Promise.resolve({ok:false,status:r.status,text:function(){return Promise.resolve(r.body||'err');},json:function(){return Promise.resolve({});}});
  var content=(typeof r==='string')?r:(typeof r.json==='string'?r.json:JSON.stringify(r.json));
  return Promise.resolve({ok:true,status:200,json:function(){return Promise.resolve({choices:[{message:{content:content}}]});},text:function(){return Promise.resolve(content);}});};
"""
        setup += """
(async function(){
try{
var r=await FigAI.requestAssist({doc:doc,instruction:'改',anchors:[],selection:[],history:[]});
console.log(JSON.stringify({ok:true,calls:__calls.length,result:r}));
}catch(e){console.log(JSON.stringify({ok:false,calls:__calls.length,error:String(e&&e.message||e),name:e&&e.name}));}
})();
"""
        return node_json(setup)

    def test_valid_single_op(self):
        good = {"reply": "建议把网格线打开", "ops": [
            {"op": "set_chart_properties", "targets": ["chart-x1"],
             "properties": {"axes": {"gridlines": True}}}]}
        out = self._run([{"status": 200, "json": good}])
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["calls"], 1)
        self.assertEqual(len(out["result"]["ops"]), 1)
        self.assertEqual(out["result"]["mode"], "model")
        self.assertNotIn("repaired", out["result"])

    def test_repairs_fullwidth_separator_without_changing_string_punctuation(self):
        raw = ('{"reply"："需逐项核对，保持原文：颜色。"， "ops":['
               '{"op":"set_chart_properties","targets":["chart-x1"],'
               '"properties":{"axes":{"gridlines":true}}}]}')
        out = self._run([raw])
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["calls"], 1)
        self.assertEqual(out["result"]["reply"], "需逐项核对，保持原文：颜色。")
        self.assertEqual(len(out["result"]["ops"]), 1)

    def test_repairs_extra_closing_brace_in_series_presentation(self):
        good = {"reply": "已更新线型", "ops": [{
            "op": "set_chart_properties", "targets": ["chart-x1"],
            "properties": {"presentation": {"version": 1,
                "series": {"color|grp|s:A": {"dash": "4 2"}}}}
        }]}
        out = self._run([json.dumps(good, ensure_ascii=False)[:-1] + ",}}"])
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["calls"], 1)
        self.assertEqual(out["result"]["ops"][0]["properties"]["presentation"]["series"]
                         ["color|grp|s:A"]["dash"], "4 2")

    def test_repairs_one_extra_closer_before_reason_for_dash_and_stroke(self):
        samples = [
            '{"reply":"线型已更新","ops":[{"op":"set_chart_properties","targets":["chart-x1"],'
            '"properties":{"presentation":{"version":1,"series":{"color|grp|s:A":{"dash":"4 2"}}}}},'
            '"reason":"按要求调整"}]}',
            '{"reply":"颜色已更新","ops":[{"op":"set_chart_properties","targets":["chart-x1"],'
            '"properties":{"presentation":{"version":1,"series":{"color|grp|s:A":{"stroke":"#009E73"}}}}},'
            '"reason":"按要求调整"}]}',
        ]
        for raw in samples:
            with self.subTest(raw=raw):
                out = self._run([raw])
                self.assertTrue(out["ok"], out)
                self.assertEqual(out["calls"], 1)
                self.assertEqual(len(out["result"]["ops"]), 1)
                self.assertEqual(out["result"]["ops"][0]["reason"], "按要求调整")

    def test_unrecoverable_json_attempt_is_not_returned_as_reply(self):
        out = self._run(['{"reply":"broken","ops":,}', '{"reply":'])
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["calls"], 2)
        self.assertEqual(out["result"]["ops"], [])
        self.assertIn("不是有效 JSON", out["result"]["ops_error"])
        self.assertNotIn("broken", out["result"]["reply"])

    def test_dash_aliases_are_normalized_before_assist_validation(self):
        good = {"reply": "线型已更新", "ops": [
            {"op": "set_style", "targets": ["chart-x1"], "style": {"dash": "dotted"}},
            {"op": "set_chart_properties", "targets": ["chart-x1"],
             "properties": {"presentation": {
                 "version": 1,
                 "series": {
                     "color|grp|s:A": {"dash": "dashed"},
                     "color|grp|s:B": {"dash": "solid"}
                 },
                 "plot": {"dashCycle": [
                     "dashed", "dotted", "dashdot", "dash-dot", "solid", "4 2", "1 2", "4 2 1 2"
                 ]}
             }}}
        ]}
        out = self._run([{"status": 200, "json": good}])
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["calls"], 1)
        self.assertEqual(out["result"]["ops"][0]["style"]["dash"], "1 2")
        pres = out["result"]["ops"][1]["properties"]["presentation"]
        self.assertEqual(pres["series"]["color|grp|s:A"]["dash"], "4 2")
        self.assertIsNone(pres["series"]["color|grp|s:B"]["dash"])
        self.assertEqual(pres["plot"]["dashCycle"],
                         ["dash", "dot", "dashdot", "dashdot", "solid", "dash", "dot", "dashdot"])

    def test_series_color_array_is_normalized_before_assist_validation(self):
        good = {"reply": "已更新系列颜色", "ops": [{
            "op": "set_chart_properties", "targets": ["chart-x1"],
            "properties": {"presentation": {"version": 1,
                "plot": {"seriesColors": ["#112233", "#445566", "#778899"]}}}
        }]}
        out = self._run([{"status": 200, "json": good}])
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["calls"], 1)
        pres = out["result"]["ops"][0]["properties"]["presentation"]
        self.assertNotIn("seriesColors", pres["plot"])
        self.assertEqual(pres["series"]["color|grp|s:A"]["stroke"], "#112233")
        self.assertEqual(pres["series"]["color|grp|s:B"]["stroke"], "#445566")

    def test_repair_then_valid(self):
        bad = {"reply": "r", "ops": [{"op": "no_such_op", "targets": ["chart-x1"]}]}
        good = {"reply": "r2", "ops": [
            {"op": "set_chart_properties", "targets": ["chart-x1"],
             "properties": {"axes": {"gridlines": True}}}]}
        out = self._run([{"status": 200, "json": bad}, {"status": 200, "json": good}])
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["calls"], 2)
        self.assertTrue(out["result"].get("repaired"))
        self.assertEqual(len(out["result"]["ops"]), 1)

    def test_invalid_twice(self):
        bad = {"reply": "保留这句", "ops": [{"op": "bogus", "targets": ["chart-x1"]}]}
        out = self._run([{"status": 200, "json": bad}, {"status": 200, "json": bad}])
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["calls"], 2)
        self.assertEqual(out["result"]["ops"], [])
        self.assertTrue(out["result"].get("ops_error"))
        self.assertEqual(out["result"]["reply"], "保留这句")

    def test_plain_text(self):
        out = self._run([{"status": 200, "json": "这是一段纯文本回答"}])
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["result"]["reply"], "这是一段纯文本回答")
        self.assertEqual(out["result"]["ops"], [])

    def test_no_key_no_fetch(self):
        out = self._run([{"status": 200, "json": {"reply": "x", "ops": []}}], configure=False)
        self.assertFalse(out["ok"])
        self.assertEqual(out["calls"], 0)
        self.assertEqual(out.get("name"), "AIError")

    def test_http_500_throws(self):
        out = self._run([{"status": 500, "body": "boom"}])
        self.assertFalse(out["ok"])
        self.assertEqual(out["calls"], 1)


class RequestOpsDashAliases(unittest.TestCase):
    def test_normalizes_style_and_presentation_dash_aliases(self):
        ops = [
            {"op": "set_style", "targets": ["chart-x1"], "style": {"dash": "dotted"}},
            {"op": "set_style", "targets": ["chart-x1"], "style": {"dash": "solid"}},
            {"op": "set_chart_properties", "targets": ["chart-x1"], "properties": {
                "presentation": {
                    "version": 1,
                    "series": {"color|grp|s:A": {"dash": "dashdot"}},
                    "plot": {"dashCycle": ["dashed", "dotted", "dash-dot", "solid"]}
                }
            }}
        ]
        setup = PRELUDE + """
FigAI.config({apiKey:'k',baseUrl:'http://x'});
FigAI.chat=async function(){return {text:%s};};
(async function(){
  var r=await FigAI.requestOps({doc:doc,instruction:'改线型'});
  console.log(JSON.stringify(r));
})();
""" % json.dumps(json.dumps({"ops": ops}, ensure_ascii=False), ensure_ascii=False)
        out = node_json(setup)
        self.assertEqual(out["ops"][0]["style"]["dash"], "1 2")
        self.assertIsNone(out["ops"][1]["style"]["dash"])
        pres = out["ops"][2]["properties"]["presentation"]
        self.assertEqual(pres["series"]["color|grp|s:A"]["dash"], "4 2 1 2")
        self.assertEqual(pres["plot"]["dashCycle"], ["dash", "dot", "dashdot", "solid"])

    def test_additional_ascii_and_chinese_dash_aliases(self):
        values = ["--", "- -", "虚线", "-.", "-.-", "点划线", ":", "..", "...", "点线"]
        ops = [{"op": "set_style", "targets": ["chart-x1"], "style": {"dash": value}}
               for value in values]
        cycle = {"plot": {"dashCycle": values}}
        setup = PRELUDE + """
FigAI.config({apiKey:'k',baseUrl:'http://x'});
FigAI.chat=async function(){return {text:%s};};
(async function(){
  var r=await FigAI.requestOps({doc:doc,instruction:'改线型'});
  console.log(JSON.stringify(r));
})();
""" % json.dumps(json.dumps({"ops": ops + [{
            "op": "set_chart_properties", "targets": ["chart-x1"],
            "properties": {"presentation": {"version": 1, "plot": cycle["plot"]}}
        }]}, ensure_ascii=False), ensure_ascii=False)
        out = node_json(setup)
        expected = ["4 2", "4 2", "4 2", "4 2 1 2", "4 2 1 2",
                    "4 2 1 2", "1 2", "1 2", "1 2", "1 2"]
        self.assertEqual([op["style"]["dash"] for op in out["ops"][:-1]], expected)
        self.assertEqual(out["ops"][-1]["properties"]["presentation"]["plot"]["dashCycle"],
                         ["dash", "dash", "dash", "dashdot", "dashdot",
                          "dashdot", "dot", "dot", "dot", "dot"])


class ImportedSvgTargetGuidance(unittest.TestCase):
    def test_element_table_groups_siblings_by_type(self):
        out = node_json(PRELUDE + """
var parent={id:'grp',type:'group',transform:{x:0,y:0,w:20,h:20}};
var children=[
 {id:'line-id',type:'line',parent_id:'grp',transform:{x:0,y:1,w:2,h:0}},
 {id:'other-id',type:'rect',parent_id:'grp',transform:{x:0,y:2,w:2,h:1}},
 {id:'path-id',type:'path',parent_id:'grp',transform:{x:0,y:3,w:2,h:1}},
 {id:'text-id',type:'text',parent_id:'grp',text:'tick',transform:{x:0,y:4,w:2,h:1}}
];
doc.elements=[parent].concat(children);
console.log(JSON.stringify(FigAI.buildAssistMessages({doc:doc,instruction:'列出元素'})));
""")
        text = json.dumps(out, ensure_ascii=False)
        positions = [text.index("| grp |"), text.index("| text-id |"),
                     text.index("| line-id |"), text.index("| path-id |"),
                     text.index("| other-id |")]
        self.assertEqual(positions, sorted(positions))

    def test_text_only_style_on_line_triggers_repair_in_both_paths(self):
        out = node_json(PRELUDE + """
FigAI.config({apiKey:'k',baseUrl:'http://x'});
doc.elements.push(
 {id:'line-x',type:'line',transform:{x:0,y:0,w:10,h:0}},
 {id:'text-x',type:'text',text:'tick',transform:{x:0,y:0,w:10,h:2},style:{}});
var bad={op:'set_style',targets:['line-x'],style:{fontSizePt:6}};
var good={op:'set_style',targets:['text-x'],style:{fontSizePt:6}};
var calls=0, prompts=[];
FigAI.chat=async function(messages){calls++;if(calls>1)prompts.push(messages[messages.length-1].content);
 return {text:JSON.stringify(calls===1?
  {ops:[bad],reply:'修正'}:{ops:[good],reply:'完成'})};};
(async function(){
 var a=await FigAI.requestAssist({doc:doc,instruction:'刻度字号改为6pt'});
 var assistPrompt=prompts[prompts.length-1];
 prompts=[];
 calls=0;
 FigAI.chat=async function(messages){calls++;if(calls>1)prompts.push(messages[messages.length-1].content);
   return {text:JSON.stringify({ops:[calls===1?bad:good],explanation:''})};};
 var b=await FigAI.requestOps({doc:doc,instruction:'刻度字号改为6pt'});
 console.log(JSON.stringify({assist:a,ops:b,assistPrompt:assistPrompt,
   opsPrompt:prompts[prompts.length-1]}));
})();
""")
        self.assertTrue(out["assist"]["repaired"])
        self.assertEqual(out["assist"]["ops"][0]["targets"], ["text-x"])
        self.assertIn("字号/字体属性只对文字元素有效", out["assistPrompt"])
        self.assertTrue(out["ops"]["repaired"])
        self.assertEqual(out["ops"]["ops"][0]["targets"], ["text-x"])
        self.assertIn("字号/字体属性只对文字元素有效", out["opsPrompt"])

    def test_series_color_array_becomes_per_chart_stroke_overrides(self):
        op = {"op": "set_chart_properties", "targets": ["chart-x1"],
              "properties": {"presentation": {"version": 1,
                  "plot": {"seriesColors": ["#112233", "#445566", "#778899"]}}}}
        setup = PRELUDE + """
FigAI.config({apiKey:'k',baseUrl:'http://x'});
FigAI.chat=async function(){return {text:%s};};
(async function(){
  var r=await FigAI.requestOps({doc:doc,instruction:'改系列颜色'});
  console.log(JSON.stringify({r:r,ids:FigData.seriesIdentity(chart.chart).map(function(s){return s.key;})}));
})();
""" % json.dumps(json.dumps({"ops": [op]}, ensure_ascii=False), ensure_ascii=False)
        out = node_json(setup)
        self.assertEqual(out["r"]["mode"], "model")
        converted = out["r"]["ops"][0]["properties"]["presentation"]
        self.assertNotIn("seriesColors", converted["plot"])
        self.assertEqual([converted["series"][key]["stroke"] for key in out["ids"]],
                         ["#112233", "#445566"])


class ApplyTemplateCanvas(unittest.TestCase):
    def test_explicit_fill_on_tall_canvas(self):
        out = node_json(PRELUDE + """
var result=[0.8,1].map(fill=>{
  var built=FigPresets.templateFromStats('tpl-scatter',chart.chart.data.inline,
    {canvas:{width_mm:100,height_mm:200},canvas_fill:fill});
  var t=built.elements.find(e=>e.type==='panel').transform;
  return [t.x,t.y,t.w,t.h].map(Math.round);
});
console.log(JSON.stringify(result));
""")
        self.assertEqual(out, [[10, 20, 80, 160], [0, 0, 100, 200]])

    def test_canvas_default_and_explicit(self):
        out = node_json(
            "require('./lib/figdoc.js');require('./lib/ops.js');require('./lib/presets.js');require('./lib/data.js');require('./lib/palette.js');\n"
            + PRESETS_LOAD +
            "var data=%s;\n" % json.dumps(DATA) +
            "var doc=FigDoc.create({width_mm:120,height_mm:90});\n"
            "doc=FigOps.applyAll(doc,[{op:'apply_template',template_id:'tpl-scatter',data:data}],{label:'t'}).doc;\n"
            "var chartEl=doc.elements.filter(function(e){return e&&e.type==='chart';})[0];\n"
            "var tr=chartEl.transform;\n"
            "var inside=tr.x>=0&&tr.y>=0&&(tr.x+tr.w)<=120.001&&(tr.y+tr.h)<=90.001;\n"
            "// 显式 canvas 优先\n"
            "var doc2=FigDoc.create({width_mm:120,height_mm:90});\n"
            "doc2=FigOps.applyAll(doc2,[{op:'apply_template',template_id:'tpl-scatter',data:data,"
            "options:{canvas:{width_mm:200,height_mm:150}}}],{label:'t'}).doc;\n"
            "var tr2=doc2.elements.filter(function(e){return e&&e.type==='chart';})[0].transform;\n"
            "console.log(JSON.stringify({inside:inside,w:tr.w,tr2:tr2,canvas:doc.canvas}));\n"
        )
        self.assertTrue(out["inside"], "chart 应完整落在 120x90 画布内: %s" % out)
        self.assertGreaterEqual(out["w"], 100, "chart 宽应≥100mm")
        # 显式 options.canvas=200x150 → 图表应更宽（按 200 排版）
        self.assertGreater(out["tr2"]["w"], out["w"], "显式 canvas 应生效")

    def test_idempotent_replay(self):
        out = node_json(
            "require('./lib/figdoc.js');require('./lib/ops.js');require('./lib/presets.js');require('./lib/data.js');require('./lib/palette.js');\n"
            + PRESETS_LOAD +
            "var data=%s;\n" % json.dumps(DATA) +
            "var doc=FigDoc.create({width_mm:120,height_mm:90});\n"
            "var op={op:'apply_template',template_id:'tpl-scatter',data:data};\n"
            "doc=FigOps.applyAll(doc,[op],{label:'t'}).doc;\n"
            "var e1=JSON.stringify(doc.elements);\n"
            "// 对同一物化 op 重放（模拟历史恢复）\n"
            "var docB=FigDoc.create({width_mm:120,height_mm:90});\n"
            "docB=FigOps.applyAll(docB,[JSON.parse(JSON.stringify(op))],{label:'t'}).doc;\n"
            "console.log(JSON.stringify({same:JSON.stringify(docB.elements)===e1}));\n"
        )
        self.assertTrue(out["same"], "同一已物化 op 重放应得到相同元素")


if __name__ == "__main__":
    unittest.main()
