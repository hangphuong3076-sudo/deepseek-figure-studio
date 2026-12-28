import {readFile,realpath,stat,lstat,mkdir,copyFile,writeFile} from 'node:fs/promises'
import {constants} from 'node:fs'
import {spawn} from 'node:child_process'
import path from 'node:path'
import {randomUUID} from 'node:crypto'
import {root} from './runtime.js'

const recipes=new Map([
  ['her_raman',['her_polarization.csv','raman_ru_nc.txt']],
  ['kinetics_dsf',['kinetics.csv','dsf.csv']],
])
const MAX_BODY=16384
const MAX_PNG=8*1024*1024
const dataFile=/\.(?:txt|csv|tsv|json|xlsx|xlsm|xls)$/i
const localOnly='请在玻尔本地项目会话中打开科研绘图。'
const invalidPath='请选择当前项目内的文件，不能通过上级目录、网络路径或链接访问外部文件。'
const fail=message=>{ throw Object.assign(new Error(message),{userMessage:message}) }

export async function projectRoot(ctx,sessionId,session) {
  if (!sessionId || typeof sessionId!=='string' || sessionId.length>256) fail(localOnly)
  const live=session || ctx.sessions.get(sessionId)
  const directory=live ? ctx.workingDirectory.get(live)
    : (await ctx.get('brainStore')?.readSession(sessionId))?.workspacePath
  if (!directory || !path.isAbsolute(directory) || /^[\\/]{2}/.test(directory)) fail(localOnly)
  return realpath(directory)
}

function within(base,file) {
  const rel=path.relative(base,file)
  return !path.isAbsolute(rel) && rel!=='..' && !rel.startsWith('..'+path.sep)
}

// Resolve existing ancestors as well as the leaf. A planned export may not
// exist yet, and a Windows junction anywhere in the path can leave the project.
export async function projectPath(cwd,value,{relative=false,file=false}={}) {
  if (typeof value!=='string' || !value.trim()) fail('请输入项目内的文件路径。')
  const local=value.trim()
  if ((relative && path.isAbsolute(local)) || /^[\\/]{2}|[\x00-\x1f]|(^|[\\/])\.\.([\\/]|$)/.test(local)
      || local.slice(path.parse(local).root.length).includes(':')) fail(invalidPath)
  const resolved=path.resolve(cwd,local)
  if (!within(cwd,resolved)) fail(invalidPath)
  let cursor=cwd
  for (const part of path.relative(cwd,resolved).split(path.sep)) {
    cursor=path.join(cursor,part)
    try {
      const entry=await lstat(cursor)
      if (entry.isSymbolicLink() || !within(cwd,await realpath(cursor))) fail(invalidPath)
    } catch (error) {
      if (error.code!=='ENOENT') throw error
      if (file) fail('找不到项目文件「'+local+'」，请核对文件名和子目录。')
      break
    }
  }
  if (file && !(await stat(resolved)).isFile()) fail('请选择数据文件，不能选择文件夹。')
  return resolved
}

export async function toolPaths(cwd,input) {
  const args={...input}
  for (const k of ['path','instrument_path','left_path','right_path','out_path','output_directory',
                   'svg_path','refresh_project','refresh_from','root']) {
    if (typeof args[k]==='string' && args[k].trim()) args[k]=await projectPath(cwd,args[k])
  }
  for (const k of ['data','table']) {
    if (args[k] && typeof args[k]==='object' && !Array.isArray(args[k])) {
      const obj={...args[k]}
      for (const field of ['instrument_path','path']) {
        if (typeof obj[field]==='string') obj[field]=await projectPath(cwd,obj[field])
      }
      args[k]=obj
    }
  }
  async function source(s,base) {
    if (typeof s==='string') return projectPath(cwd,path.resolve(base,s))
    if (s && typeof s.path==='string') return {...s,path:await projectPath(cwd,path.resolve(base,s.path))}
    return s
  }
  if (args.input_source!=null) args.input_source=Array.isArray(args.input_source)
    ? await Promise.all(args.input_source.map(v=>source(v,cwd))) : await source(args.input_source,cwd)
  if (Array.isArray(args.patterns)) args.patterns=await Promise.all(args.patterns.map(async p=>{
    const row=await source(p,args.root||cwd)
    return typeof row?.file==='string' ? {...row,file:await source(row.file,args.root||cwd)} : row
  }))
  return args
}

async function requestBody(req) {
  if (req.method!=='POST' || !/^application\/json(?:\s*;|$)/i.test(req.headers['content-type']||'')) fail('请在绘图面板提交 JSON 请求。')
  const chunks=[]
  let size=0
  for await (const chunk of req) {
    const data=Buffer.from(chunk)
    size+=data.length
    if (size>MAX_BODY) fail('只需提交两个本地路径，请勿在这里粘贴原表。')
    chunks.push(data)
  }
  try {
    const parsed=JSON.parse(Buffer.concat(chunks).toString('utf8'))
    if (parsed && typeof parsed==='object' && !Array.isArray(parsed)) return parsed
  } catch {}
  fail('绘图请求格式无效。')
}

async function draw(ctx,workers,body,state) {
  const {sessionId,recipe,demo}=body
  if (!recipes.has(recipe) || typeof demo!=='boolean') fail('请选择有效的双图模板和数据来源。')
  const cwd=await projectRoot(ctx,sessionId)
  const args={recipe}
  if (recipe==='kinetics_dsf') {
    const ref=demo?'WT':body.reference_group
    if (typeof ref!=='string' || !ref.trim()) fail('请根据实验记录填写参照组名。')
    args.reference_group=ref.trim()
    if (demo) args.y_label='Initial rate (a.u.)'
    else if (typeof body.y_label==='string' && body.y_label.trim()) args.y_label=body.y_label.trim()
  }
  if (!demo) {
    for (const key of ['left_path','right_path']) {
      const name=await projectPath(cwd,body[key],{relative:true,file:true})
      if (!dataFile.test(name)) fail('请使用 TXT、CSV、TSV、JSON 或 Excel 表格。')
      args[key]=name
    }
    if (args.left_path.toLowerCase()===args.right_path.toLowerCase()) fail('左右图需要两个不同的文件。')
  }
  const folder=await figureFolder(cwd,demo?'示例':args.left_path)
  if (demo) {
    const src=path.join(folder,'原始数据')
    await mkdir(src)
    const files=recipes.get(recipe)
    for (const name of files) await copyFile(path.join(root,'bohrium','samples',name),path.join(src,name),constants.COPYFILE_EXCL)
    args.left_path=path.join(src,files[0])
    args.right_path=path.join(src,files[1])
  }
  args.output_directory=await unused(folder,'双图')
  state.out=path.relative(cwd,args.output_directory).split(path.sep).join('/')
  const exec={agent:{session:{id:sessionId}},signal:state.signal}
  const result=await workers.call('figure_data_pair',args,exec,cwd,args)
  if (result.output_directory!==args.output_directory) fail('交付未完成，不能确认所有输出文件。')
  const {D,G,raw_ratio,corrected_ratio,acquisition,tm,reference_group,target_group,delta_tm,n}=result.metrics
  return {ok:true,...await delivery(cwd,result),
    metrics:{D,G,raw_ratio,corrected_ratio,acquisition,tm,reference_group,target_group,delta_tm,n},
    warnings:result.warnings || []}
}

// Report only files that really exist inside the project.
async function delivery(cwd,{status,output_directory,delivery_files:names},picture=true) {
  if (status!=='ready_for_review' || !Array.isArray(names)
      || !['figure.png','figure.svg','figure.pdf'].every(name=>names.includes(name))) fail('交付未完成，不能确认所有输出文件。')
  for (const name of names) {
    if (!name || path.basename(name)!==name) fail('交付清单包含异常路径。')
    await projectPath(cwd,path.join(output_directory,name),{file:true})
  }
  const files={output_directory:relative(cwd,output_directory),delivery_files:names}
  if (!picture) return files
  const png=path.join(output_directory,'figure.png')
  if ((await stat(png)).size>MAX_PNG) fail('图像过大，请在成果目录中打开原图。')
  return {preview:'data:image/png;base64,'+(await readFile(png)).toString('base64'),...files}
}

function endpoint(action,run,parse=requestBody) {
  return {kind:'exact',path:'/scix-figure-studio/api/'+action,async handler(req,res) {
    const gone=new AbortController(),state={signal:gone.signal}
    res.on('close',()=>{ if (!res.writableEnded) gone.abort() })
    let output,code=200
    try {
      output=await run(req,await parse(req),state)
    } catch (error) {
      code=error.userMessage?400:500
      output={ok:false,error:String(error.userMessage || '绘图未完成。'+error.message).slice(0,700),
        ...(state.out ? {output_directory:state.out,next_action:'请先核对文件、玻尔 Python 和本次输出目录，再决定是否重新生成。'} : {})}
    }
    res.writeHead(code,{'content-type':'application/json; charset=utf-8','cache-control':'no-store'})
    res.end(JSON.stringify(output))
  }}
}

export function pairRoute(ctx,workers) {
  const busy=new Set()
  return endpoint('pair',async (_req,body,state)=>{
    if (busy.has(body.sessionId)) fail('本会话正在出图，请等待当前任务完成。')
    busy.add(body.sessionId)
    try { return await draw(ctx,workers,body,state) }
    finally { busy.delete(body.sessionId) }
  })
}

// ---------------------------------------------------------------------------
// One-click figures. The panel uploads raw files, names a template and gets the finished figure back.
// Everything that belongs to one upload stays in one project folder:
//   科研绘图/<time>-<name>/{原始数据,参考截图,标准期刊版,叠放瀑布版,...}
// ---------------------------------------------------------------------------

const PARENT = '科研绘图'
const MAX_UPLOAD = 32 * 1024 * 1024
const MAX_FILES = 12
const demos = new Set(['general','electrochem','spectrum','diffraction','surface','thermal','chromatography'])
const reservedName = /^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?$/i
export const relative = (cwd, file) => path.relative(cwd, file).split(path.sep).join('/')
const localStamp = () => new Date(Date.now() - new Date().getTimezoneOffset() * 60000)
  .toISOString().replace(/\D/g, '').slice(0, 14).replace(/^(\d{8})/, '$1-')

function header(req, name) {
  const value = String(req.headers[name] || '').trim()
  try { return decodeURIComponent(value) } catch { return value }
}

function uploadName(value) {
  let base = String(value || '').trim().replace(/\\/g, '/').split('/').pop() || ''
  base = base.replace(/[\x00-\x1f:*?"<>|]/g, '_').replace(/^\.+/, '').replace(/[. ]+$/, '')
  if (!base) fail('请选择要上传的数据文件。')
  const ext = path.extname(base)
  if (base.length > 120) base = base.slice(0, Math.max(1, 120 - ext.length)) + ext
  return reservedName.test(base) ? '_' + base : base
}

async function readUpload(req) {
  if (req.method !== 'POST' || !/^application\/octet-stream(?:\s*;|$)/i.test(req.headers['content-type'] || '')) fail('上传请求格式无效。')
  const chunks = []
  let size = 0
  for await (const chunk of req) {
    size += chunk.length
    if (size > MAX_UPLOAD) fail('单个文件不能超过 32 MiB。更大的仪器文件请在完整工作台里导入。')
    chunks.push(Buffer.from(chunk))
  }
  if (!size) fail('这个文件是空的。')
  return Buffer.concat(chunks, size)
}

function isPicture(data) {
  const head = data.subarray(0, 12).toString('latin1')
  return head.startsWith('\x89PNG') || head.startsWith('\xff\xd8\xff') || head.startsWith('GIF8')
    || (head.startsWith('RIFF') && head.slice(8) === 'WEBP')
}

// Uploads sit in <folder>/原始数据 and their figures next to it. Any other file gets a folder of its own.
export async function figureFolder(cwd, file) {
  const folder = path.dirname(path.dirname(file))
  return path.basename(path.dirname(file)) === '原始数据' && path.basename(path.dirname(folder)) === PARENT ? folder : newFolder(cwd, file)
}

async function unused(folder, name) {
  for (let n = 1; ; n++) {
    const target = path.join(folder, n > 1 ? name + '-' + n : name)
    if (!await lstat(target).catch(() => null)) return target
  }
}

async function newFolder(cwd, label) {
  const parent = await projectPath(cwd, PARENT)
  await mkdir(parent, {recursive:true})
  const name = localStamp() + '-' + path.parse(label).name.slice(0, 40).replace(/[. ]+$/, '')
  for (let n = 1; ; n++) {
    const folder = path.join(parent, n > 1 ? name + '-' + n : name)
    try { await mkdir(folder); return folder } catch (error) { if (error.code !== 'EEXIST' || n > 50) throw error }
  }
}

async function store(directory, name, data) {
  await mkdir(directory, {recursive:true})
  const {name:stem, ext} = path.parse(name)
  for (let n = 1; ; n++) {
    const target = path.join(directory, n > 1 ? `${stem} (${n})${ext}` : name)
    try { await writeFile(target, data, {flag:'wx'}); return target } catch (error) { if (error.code !== 'EEXIST' || n > 50) throw error }
  }
}

export function uploadRoute(ctx, onUse = () => {}) {
  return endpoint('upload', async (req, data) => {
    const session = header(req, 'x-figure-session'), cwd = await projectRoot(ctx, session)
    onUse(session)
    const name = uploadName(header(req, 'x-figure-name'))
    const picture = header(req, 'x-figure-role') === 'reference'
    if (picture && !isPicture(data)) fail('参考截图请用 PNG、JPG、WebP 或 GIF。')
    const wanted = header(req, 'x-figure-folder')
    if (wanted && !/^科研绘图\/[^\\/]+$/.test(wanted)) fail(invalidPath)
    const folder = wanted ? await projectPath(cwd, wanted, {relative:true}) : await newFolder(cwd, name)
    const target = await store(path.join(folder, picture ? '参考截图' : '原始数据'), name, data)
    return {ok:true, file:relative(cwd, target), folder:relative(cwd, folder), name:path.basename(target)}
  }, readUpload)
}

// What the user decided about a figure. Everything else in a request is ignored.
export function choices(body) {
  const {technique, samples, x_range:range} = body, args = body.fixed === true ? {fixed:true} : {}
  for (const key of ['x_label', 'y_label', 'sheet']) if (typeof body[key] === 'string' && body[key].trim()) args[key] = body[key].trim()
  if (typeof technique === 'string' && technique) args.technique = technique
  if (samples && typeof samples === 'object' && !Array.isArray(samples)) {
    args.samples = Object.fromEntries(Object.entries(samples).filter(([, name]) => name === false || typeof name === 'string'))
  }
  if (Array.isArray(range) && range.length === 2 && range.every(Number.isFinite)) args.x_range = range
  return args
}

// With `variants` the pictures come back at once and nothing is written. With `variant` the files are made.
export function quickRoute(ctx, workers, onUse = () => {}) {
  const last = new Map()
  return endpoint('quick', async (_req, body, state) => {
    const {sessionId, kind, variant, variants, demo} = body
    const cwd = await projectRoot(ctx, sessionId)
    let files = body.sources
    if (demo === true) {
      if (!demos.has(kind)) fail('这类图没有示例数据。')
      const folder = await newFolder(cwd, '示例')
      const data = await readFile(path.join(root, 'bohrium', 'samples', 'quick-' + kind + '.csv'))
      files = [relative(cwd, await store(path.join(folder, '原始数据'), '合成示例.csv', data))]
    }
    if (!Array.isArray(files) || !files.length || files.length > MAX_FILES) fail(`请先选择数据文件，一次最多 ${MAX_FILES} 个。`)
    const paths = []
    for (const file of files) paths.push(await projectPath(cwd, file, {relative:true, file:true}))
    if (!variants) onUse(sessionId)
    const args = {kind, paths, ...(variants ? {variants} : {variant, output_root:await figureFolder(cwd, paths[0])}), ...choices(body)}
    // The worker draws one figure at a time. A click that was replaced while it waited is dropped here.
    const before = last.get(sessionId)
    const job = (async () => {
      await before?.catch(() => {})
      state.signal.throwIfAborted()
      return workers.call('figure_quick', args, {agent:{session:{id:sessionId}}, signal:state.signal}, cwd, args)
    })()
    last.set(sessionId, job)
    const result = await job.finally(() => { if (last.get(sessionId) === job) last.delete(sessionId) })
    if (variants) return {ok:true, previews:result.previews, sources:files}
    state.out = relative(cwd, result.output_directory)
    const {ask, drawn, notes, samples, sheet, sheets, template, titles, unused, warnings, x_span} = result
    return {ok:true, ...await delivery(cwd, result, false), sources:files, ask, drawn, notes, samples, sheet, sheets, template, titles, unused, warnings, x_span}
  })
}

// A finished picture for the clipboard, and its folder in the file manager.
export function pictureRoute(ctx) {
  return endpoint('picture', async (_req, body) => {
    const cwd = await projectRoot(ctx, body.sessionId), file = await projectPath(cwd, body.path, {relative:true, file:true})
    if (path.basename(file) !== 'figure.png' || (await stat(file)).size > MAX_PNG) fail('这张图太大，请打开文件夹后使用。')
    return {ok:true, png:(await readFile(file)).toString('base64')}
  })
}

const showFolder = folder => new Promise((done, broken) => {
  const child = spawn('explorer.exe', [folder], {detached:true, stdio:'ignore'})
  child.on('error', broken)
  child.on('spawn', () => { child.unref(); done() })
})

export function folderRoute(ctx, show = showFolder) {
  return endpoint('folder', async (_req, body) => {
    const cwd = await projectRoot(ctx, body.sessionId), folder = await projectPath(cwd, body.path, {relative:true})
    if (!(await stat(folder).catch(() => null))?.isDirectory()) fail(body.path === PARENT ? '这个项目里还没有画过图。' : '这个文件夹已经不在了，请重新出图。')
    await show(folder)
    return {ok:true}
  })
}

// The panel calls this when the pointer enters it. Starting the worker takes longer than drawing.
export function warmRoute(ctx, workers) {
  return endpoint('warm', async (_req, {sessionId}, {signal}) => {
    const cwd = await projectRoot(ctx, sessionId)
    await workers.call('figure_quick', {warm:true}, {agent:{session:{id:sessionId}}, signal}, cwd, {})
    return {ok:true}
  })
}

// The full workbench: empty, with a finished figure, or with a raw file in its import wizard.
export function workbenchRoute(ctx, workers) {
  return endpoint('workbench', async (_req, {sessionId, project, source}, {signal}) => {
    const cwd = await projectRoot(ctx, sessionId)
    const args = {}
    if (project) args.project = await projectPath(cwd, project, {relative:true, file:true})
    else if (source) {
      const file = await projectPath(cwd, source, {relative:true, file:true})
      args.assistant_import = {token:randomUUID().replace(/-/g, ''), files:[{name:path.basename(file), path:file}]}
    }
    const {url} = await workers.call('figure_open_viewer', args, {agent:{session:{id:sessionId}}, signal}, cwd, args)
    return {ok:true, url}
  })
}
