import {readFileSync} from 'node:fs'
import {defineTool} from '@deepseek-ai/dsh-tools'
import {hostDescription,hostParameterDescription} from '../mcp/host-catalog.mjs'
import {createHostReplies,hasReplyMode,queryElements} from '../mcp/host-replies.mjs'
import {mayWrite} from '../mcp/host-runtime.mjs'
import {createWorkers} from './runtime.js'
import {choices,figureFolder,folderRoute,pairRoute,pictureRoute,projectPath,projectRoot,quickRoute,relative,toolPaths,uploadRoute,warmRoute,workbenchRoute} from './project.js'

export const name='scix-figure-studio'
export const inject=['tools','webServer','sessions','workingDirectory']
const {tools}=JSON.parse(readFileSync(new URL('../mcp/tools.json',import.meta.url),'utf8'))
const first=t=>Array.isArray(t)?t[0]:t

// SciX accepts the top-level defineTool dialect. Nested document validation
// stays in the original MCP server and follows the installed tools.json.
function parameters(tool) {
  const out={}
  const {properties,required=[]}=tool.inputSchema
  for (const [key,p] of Object.entries(properties)) {
    if (tool.name==='figure_review' && key==='png_base64') continue
    const type=first(p.type)||'string'
    const spec={type,description:hostParameterDescription(tool,key,p)}
    if (required.includes(key)) spec.required=true
    if (type==='object') spec.additionalProperties=true
    if (type==='array' && p.items?.type) {
      spec.items={type:first(p.items.type)}
      if (spec.items.type==='object') spec.items.additionalProperties=true
    }
    if (key==='input_source') spec.description='项目内原始文件路径数组，如 ["原表.csv","光谱.txt"]。'
    if (key==='labels') spec.description='面板标签字符串，如 a。逐个命名请用 figure_apply_edits 的 panel_layout 和 panel.labels 数组。'
    out[key]=spec
  }
  if (mayWrite(tool.name)) out.retry_after_check={type:'string',description:'仅在检查目标后填写回执丢失的操作编号。'}
  if (hasReplyMode(tool)) out.reply_mode={type:'string',description:'默认 compact，全文用 full。'}
  if (['figure_templates','figure_journals'].includes(tool.name)) out.detail_id={type:'string',description:'仅查询指定 ID。'}
  if (tool.name==='figure_anchors') out.element_query={type:'object',additionalProperties:true,
    description:'查图元 {id?,type?,text?,offset?}。'}
  return out
}

// Most data figures need one call and no document in between. It is also the door to all other tools.
const quickTool={
  name:'figure_quick',
  description:'把项目里的原始数据（CSV、TXT、Excel、光谱和各类仪器文件）一步画成可投稿的图，写出 SVG、PDF、300 DPI PNG 和可编辑工程。数值、列名、单位只取自文件。要画数据图就用它，不要自己写绘图脚本。'
    +'分峰拟合、BET、EIS、XRD、电池、质谱分析，双图拼版，示意图，改图和审查由其余 figure_* 工具完成：第一次调用本工具后它们才出现，不需要出图时不传 paths 即可。',
  parameters:{
    paths:{type:'array',items:{type:'string'},description:'项目内数据文件。同一种测量每个样品一个文件时一起给。'},
    kind:{type:'string',enum:['general','electrochem','spectrum','diffraction','surface','thermal','chromatography'],
      description:'默认 general，按表头自动识别测量类型。'},
    variant:{type:'string',enum:['journal','compare','stack','annotated','bars','box'],
      description:'journal 单栏全部样品（默认）；compare 双栏一样品一格；stack 叠放；annotated 标出实测峰位或特征值；bars 柱状图加误差；box 箱线图。后两种只用于 general。'},
    technique:{type:'string',description:'返回里有 ask.technique 时，问过用户再填其中的 key。'},
    samples:{type:'object',additionalProperties:true,description:'改名或不画：{"原名":"图上的名字","另一条":false}，原名见返回的 samples。'},
    x_range:{type:'array',items:{type:'number'},description:'只画这一段横轴，如 [800,2000]。'},
    x_label:{type:'string',description:'横轴标题，默认取自文件。'},
    y_label:{type:'string',description:'纵轴标题，默认取自文件。返回里有 ask.y 时先问用户单位，再带上它重画。'},
    sheet:{type:'string',description:'文件里有几组数据时画哪一组，见返回的 sheets。'},
  },
}

export function apply(ctx,config={}) {
  const workers=createWorkers(ctx,config)
  const replies=createHostReplies()
  // The other definitions would cost every request of every chat 9,000 tokens. A chat gets them once it draws.
  const drawing=new Map()
  const open=id=>drawing.set(String(id),true)
  async function drewBefore(id) {
    const calls=await ctx.get('brainStore').readSessionEventsOfType(id,'tool/call')
    return calls.some(({event})=>String(event?.data?.name).startsWith('figure_'))
  }
  function isOpen(session) {
    if (!session?.id) return true
    const id=String(session.id)
    // A host that cannot tell keeps every tool visible.
    if (!drawing.has(id)) drawing.set(id,drewBefore(id).catch(()=>true))
    return drawing.get(id)
  }
  ctx.effect(()=>()=>{ workers.close(); replies.clear() })
  for (const route of [uploadRoute(ctx,open),quickRoute(ctx,workers,open),pairRoute(ctx,workers),warmRoute(ctx,workers),workbenchRoute(ctx,workers),
    pictureRoute(ctx),folderRoute(ctx)]) {
    ctx.effect(()=>ctx.webServer.register(route))
  }
  ctx.tools.register(defineTool({
    ...quickTool,
    output:{schema:{type:'object',additionalProperties:true},render:(_args,value)=>[{type:'text',text:JSON.stringify(value)}]},
    async execute({paths=[],kind='general',variant='journal',...wishes},exec) {
      const session=exec?.agent?.session
      const cwd=await projectRoot(ctx,session?.id,session)
      open(session.id)
      if (!paths.length) return {ok:true,available_from_next_step:tools.map(tool=>tool.name)}
      const files=await Promise.all(paths.map(file=>projectPath(cwd,file,{file:true})))
      const args={kind,variant,paths:files,output_root:await figureFolder(cwd,files[0]),...choices(wishes)}
      const {output_directory,titles,...result}=await workers.call('figure_quick',args,exec,cwd,args)
      return {...result,output_directory:relative(cwd,output_directory),x_label:titles[0],y_label:titles.slice(1).join(' / ')}
    },
  }))
  for (const tool of tools) {
    const review=tool.name==='figure_review'
    ctx.tools.register(defineTool({
      name:tool.name,parameters:parameters(tool),
      description:review?'离线规则审阅图稿。不会调用模型或发送图片，不能代替目视核验。':
        tool.name==='figure_panel_layout'?'将 panel 子元素排入行列网格，默认间距 2 mm。':hostDescription(tool),
      output:{schema:{type:'object',additionalProperties:true},render:replies.render},
      async execute(input,exec) {
        const session=exec?.agent?.session
        const cwd=await projectRoot(ctx,session?.id,session)
        const request=replies.expand(input,exec,tool.name)
        if (tool.name==='figure_anchors' && Object.hasOwn(request,'element_query')) {
          return queryElements(request.doc,request.element_query)
        }
        const args=review ? {doc:request.doc,journal_id:request.journal_id,offline_only:true}
          : await toolPaths(cwd,request)
        const result=await workers.call(tool.name,args,exec,cwd,input)
        return replies.prepare(tool.name,input,exec,result)
      },
    }),{when:({agent})=>isOpen(agent?.session)})
  }
}
