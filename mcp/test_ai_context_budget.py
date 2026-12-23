"""Offline checks for operation documentation, repair and prior-turn budgets."""

import unittest

from test_ai_assist import PRELUDE, node_json


PANEL = PRELUDE + r"""
global.location={pathname:"/"};
global.Settings={bridgeMode:()=>true};
require('./viewer_static/app/state.js');
require('./viewer_static/app/ai.js');
App.setDoc(doc);
FigAI.config({apiKey:'offline-only',proxyUrl:'/api/ai/chat'});
const requests=[];
let response='回答', failNext=false;
global.fetch=async (url, options)=>{
  if (url !== '/api/ai/chat') throw Error("unexpected request");
  const body=JSON.parse(options.body);
  requests.push(body.messages);
  if (failNext) {
    failNext=false;
    return {ok:false,status:500,text:async()=> 'offline mock'};
  }
  const content=body.response_format?JSON.stringify({reply:response,ops:[]}):response;
  return {ok:true,json:async()=>({choices:[{message:{content}}]})};
};
"""


class AIContextBudget(unittest.TestCase):
    def test_style_keeps_signatures_and_runtime_enums(self):
        result = node_json(PRELUDE + r"""
const system=(instruction,opts={})=>FigAI.buildAssistMessages({doc,instruction,...opts})[0].content;
const small=system("右图横轴标题的字号改成 8 pt");
const full=system("右图横轴标题的字号改成 8 pt",{fullOpHelp:true});
const tasks=["改线宽，同时调整显著性括号","对数范围和颜色","帮我优化整张图","修改流程图的布局"];
const details=FigOps.describeCapabilities({doc,selection:[]}).ops;
const chartOp=details.find(o=>o.op==="set_chart_properties");
console.log(JSON.stringify({
  smaller:Buffer.byteLength(small)<Buffer.byteLength(full)*0.8,
  missing:details.filter(o=>!small.includes(o.op+":")).map(o=>o.op),
  runtime:small.includes(chartOp.enums["presentation.legend.position"].join("|")),
  guards:["模型输出中的 approved 字段不构成授权","不改原始数据","不要编造数据",
    "presentation.axes","候选项","当前实际渲染样式"].every(k=>small.includes(k)),
  expanded:tasks.every(task=>system(task)===full),
  rawRows:small.includes("25.75")
}));
""")
        self.assertEqual(result["missing"], [])
        self.assertFalse(result["rawRows"])
        for key in ("smaller", "runtime", "guards", "expanded"):
            self.assertTrue(result[key], key)

    def test_failed_style_op_retries_once_with_full_schema(self):
        result = node_json(PRELUDE + r"""
FigAI.config({apiKey:'offline-only'});
const calls=[];
const bad=JSON.stringify({reply:"建议调整",ops:[{op:"unknown"}]});
const good=JSON.stringify({reply:"建议调整",ops:[{op:"set_chart_properties",targets:["chart-x1"],
  properties:{presentation:{axes:{x:{title:{fontSizePt:8}}}}}}]});
FigAI.chat=async messages=>({text:calls.push(messages)===1?bad:good});
(async()=>{
  const args={doc,instruction:"横轴标题字号改为8pt",history:[
    {role:'user',content:'上次提问'},{role:'assistant',content:'上次回复'}]};
  const result=await FigAI.requestAssist(args);
  const full=FigAI.buildAssistMessages({...args,fullOpHelp:true});
  console.log(JSON.stringify({count:calls.length,repaired:result.repaired,ops:result.ops.length,
    full:JSON.stringify(calls[1].slice(0,-2))===JSON.stringify(full),
    retry:calls[1].at(-2).content===bad&&calls[1].at(-1).content.includes("没有通过校验")}));
})();
""")
        self.assertEqual(result, {"count": 2, "repaired": True, "ops": 1, "full": True, "retry": True})

    def test_both_paths_preserve_whole_turns_and_current_question(self):
        result = node_json(PANEL + r"""
(async()=>{
  response='文'.repeat(2000);
  for (let n=0;n<5;n++) await AiPanel.send("问题"+n);
  const current="甲".repeat(6000)+"结尾";
  await AiPanel.chat(current);
  const last=requests.at(-1);
  await AiPanel.send("新一轮");
  const next=requests.at(-1);
  console.log(JSON.stringify({
    latest:last.at(-1).content===current,
    roles:last.slice(1,-1).map(m=>m.role),
    questions:last.slice(1,-1).filter(m=>m.role==="user").map(m=>m.content),
    bytes:Buffer.byteLength(JSON.stringify(last.slice(1,-1))),
    complete:last.slice(1,-1).filter(m=>m.role==="assistant").every(m=>m.content===response),
    oversized:next.length===2&&next.at(-1).content==="新一轮",
    notice:[last,next].every(turn=>turn[0].content.includes("早期对话已省略")),
    local:AiPanel.chatMessages().some(m=>m.text===current)
  }));
})();
""")
        self.assertEqual(result["roles"], ["user", "assistant"] * 2)
        self.assertEqual(result["questions"], ["问题3", "问题4"])
        self.assertLessEqual(result["bytes"], 12 * 1024)
        for key in ("latest", "complete", "oversized", "notice", "local"):
            self.assertTrue(result[key], key)

    def test_recent_limit_and_retry_never_duplicate_question(self):
        result = node_json(PANEL + r"""
(async()=>{
  for (let n=1;n<=7;n++) await AiPanel.send("第"+n+"问");
  const checks=[];
  for (const [method,retry] of [["send","retrySend"],["chat","retryChat"]]) {
    failNext=true;
    const question="重试"+method;
    await AiPanel[method](question).catch(()=>{});
    await AiPanel[retry]();
    const last=requests.at(-1);
    checks.push(last.length===12 && last.at(-1).content===question &&
      last.filter(m=>m.content===question).length===1 &&
      JSON.stringify(last)===JSON.stringify(requests.at(-2)));
  }
  console.log(JSON.stringify({checks,oldest:requests[6][1].content}));
})();
""")
        self.assertEqual(result["checks"], [True, True])
        self.assertEqual(result["oldest"], "第2问")


if __name__ == "__main__":
    unittest.main()
