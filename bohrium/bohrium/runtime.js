import {spawn} from 'node:child_process'
import {createHash} from 'node:crypto'
import {readFileSync} from 'node:fs'
import {homedir} from 'node:os'
import path from 'node:path'
import {createInterface} from 'node:readline'
import {fileURLToPath} from 'node:url'
import {runtimeBuild, buildWarning, createTransport, guardedCall} from '../mcp/host-runtime.mjs'
import {decodeHostPayload, toolFailure} from '../mcp/host-replies.mjs'

export const root = fileURLToPath(new URL('../', import.meta.url))
const build = {...runtimeBuild(root), version:JSON.parse(readFileSync(path.join(root,'package.json'))).version}
const home = process.env.DSH_HOME || process.env.LOCALAPPDATA || homedir()
const hash = text => createHash('sha256').update(text).digest('hex').slice(0,24)

async function launch(ctx, config, cwd, sessionKey, signal) {
  const explicit = config.python?.trim()
  const service = ctx.get('brainPython')
  const runtime = explicit ? {python:explicit} : service ? await service.resolve({signal}) : {python:'python3'}
  signal.throwIfAborted()
  if (!runtime.python) throw new Error('玻尔 Python 未就绪，可在插件环境配置 SCIX_FIGURE_PYTHON。')
  // Pass only OS variables and the managed interpreter settings to the worker.
  const env = {}
  for (const [key,val] of Object.entries(process.env)) {
    if (/^(path|pathext|systemroot|windir|comspec|temp|tmp|userprofile|home|homedrive|homepath|localappdata|appdata|programdata|programfiles(\(x86\))?|lang|lc_all|number_of_processors)$/i.test(key)) env[key]=val
  }
  Object.assign(env,runtime.env,{
    FIGURE_DATA_DIR:path.join(home,'scix-figure-studio',sessionKey),
    FIGURE_NODE:process.versions.electron ? (process.env.FIGURE_NODE || 'node') : process.execPath,
    FIGURE_HEADLESS:'1', PYTHONUTF8:'1',
    PYTHONNOUSERSITE:'1', PYTHONDONTWRITEBYTECODE:'1', NO_PROXY:'127.0.0.1,localhost',
  })
  for (const key of Object.keys(env)) {
    if (/^(?:ELECTRON_RUN_AS_NODE|FIGURE_LLM_BRIDGE|FIGURE_KEY_FILE|DEEPSEEK_.+|BOHR_.+|ACCESS_KEY|OPENAI_API_KEY)$/i.test(key)) delete env[key]
  }
  const proc=spawn(runtime.python,['-s','-B',path.join(root,'bohrium','worker.py')],{
    cwd,env,windowsHide:true,stdio:['pipe','pipe','inherit'],
  })
  const link=createTransport(proc,createInterface({input:proc.stdout,terminal:false}))
  const abort=()=>link.stop('科研绘图已停用。')
  signal.addEventListener('abort',abort,{once:true})
  try {
    const hello=await link.request('initialize',{protocolVersion:'2024-11-05',capabilities:{},
      clientInfo:{name:'scix-figure-studio',version:build.version}})
    signal.throwIfAborted()
    const warning=buildWarning(build,hello?.serverInfo || {})
    if (warning) throw new Error(warning)
    return link
  } catch (error) {
    link.stop('绘图服务初始化失败')
    throw new Error('绘图服务启动失败，请核对玻尔 Python 或 SCIX_FIGURE_PYTHON 设置。'+error.message)
  } finally {
    signal.removeEventListener('abort',abort)
  }
}

// Separate process cwd, Python state and editable canvas for each project session.
// Idle drawing workers retire without interrupting an active tool or an open viewer.
export function createWorkers(ctx, config) {
  const workers=new Map()
  const stop=new AbortController()
  function retire(key,state) {
    clearTimeout(state.timer)
    state.link?.stop('绘图服务已关闭')
    workers.delete(key)
  }
  async function call(name,args,exec,cwd,input) {
    stop.signal.throwIfAborted()
    const key=hash(JSON.stringify([exec.agent.session.id,cwd]))
    let state=workers.get(key)
    if (!state) {
      state={active:0, viewer:false}
      workers.set(key,state)
    }
    clearTimeout(state.timer)
    state.active++
    try {
      if (!state.link || state.link.closed) {
        if (!state.starting) {
          state.viewer=false
          state.starting=launch(ctx,config,cwd,key,stop.signal)
            .then(link=>state.link=link).finally(()=>{state.starting=null})
        }
        await state.starting
      }
      stop.signal.throwIfAborted()
      exec.signal?.throwIfAborted()
      const link=state.link
      const payload=await guardedCall(name,args,exec,async params=>{
        const result=await link.request('tools/call',{name,arguments:params})
        let value
        try {
          value=decodeHostPayload(result?.content?.[0]?.text)
          if (typeof value?.ok!=='boolean') throw new Error()
        } catch {
          throw Object.assign(new Error('绘图服务回执不完整，请先检查目标目录。'),{code:'FIGURE_RPC_INTERRUPTED'})
        }
        if (!value.ok) {
          const err=toolFailure(name,value,{input,exec})
          if (value.error_code==='VIEWER_WRITE_UNCONFIRMED') err.code='FIGURE_RPC_INTERRUPTED'
          err.userMessage=value.error
          throw err
        }
        return value
      })
      if (name==='figure_open_viewer') state.viewer=true
      return payload
    } finally {
      if (!--state.active && !state.viewer && !stop.signal.aborted) {
        state.timer=setTimeout(()=>retire(key,state),5*60*1000)
        state.timer.unref?.()
      }
    }
  }
  return {call, close() {
    stop.abort()
    for (const [key,state] of workers) retire(key,state)
  }}
}
