// node --experimental-vm-modules --test mcp/test_host_runtime.mjs
import test from 'node:test'
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { readFileSync } from 'node:fs'
import { performance } from 'node:perf_hooks'
import vm from 'node:vm'
import { loadHost, loadHostModule, serverInfo } from './host-test-fixture.mjs'
import { createTransport, guardedCall, buildWarning } from './host-runtime.mjs'

test('entry resolves explicit interpreters ahead of cached PATH probes on every platform', async () => {
  for (const platform of ['win32','darwin','linux']) {
    const calls = []
    const env = {FIGURE_PYTHON:' env python '}
    const plugin = await loadHostModule(null, {
      process:{env, stdout:{isTTY:false}, platform}, existsSync:() => false,
      spawnSync(bin, args, opts) {
        assert.equal(args[0], '-c')
        assert.match(args[1], /sys.version_info/)
        assert.ok(opts.windowsHide && opts.timeout > 0)
        calls.push(bin)
        return {status:bin === 'python3' && platform === 'win32' ? null : 0}
      },
    })
    assert.equal(plugin.resolvePython({python:' user python '}), 'user python')
    assert.equal(plugin.resolvePython({python:' '}), 'env python')
    assert.deepEqual(calls, [])
    delete env.FIGURE_PYTHON
    const expected = platform === 'win32' ? 'python' : 'python3'
    assert.equal(plugin.resolvePython(), expected)
    assert.equal(plugin.resolvePython(), expected)
    assert.deepEqual(calls, platform === 'win32' ? ['python3','python'] : ['python3'])
    env.FIGURE_PYTHON = 'changed'
    assert.equal(plugin.resolvePython(), 'changed')
    assert.equal(plugin.resolvePython({python:'override'}), 'override')
  }
})

test('batch defaults register every tool without spawning the viewer or backend', async () => {
  for (const [platform,isTTY,env] of [
    ['win32',true,{CI:'1'}], ['darwin',true,{FIGURE_HEADLESS:'1'}],
    ['win32',false,{}], ['linux',true,{}],
  ]) {
    const options = {process:{platform, stdout:{isTTY}, env}}
    const plugin = await loadHostModule(() => assert.fail('unexpected subprocess'), options)
    assert.equal(plugin.viewerDefault(), false)
    if (isTTY) assert.equal(plugin.viewerDefault({WAYLAND_DISPLAY:'test'}), true)
    const registered = []
    let dispose
    plugin.apply({tools:{register:t => registered.push(t.name)}, effect:f => { dispose = f() },
      logger:{warn:msg => assert.fail(msg)}}, {python:'mock',viewerPort:8791})
    assert.ok(registered.includes('figure_data_pair'))
    assert.ok(registered.includes('figure_open_viewer'))
    await dispose()
  }
})

const tick = () => new Promise(resolve => setImmediate(resolve))
const exec = {agent:{session:{id:'test-runtime'}}}
function child({autoDrain = true} = {}) {
  const proc = new EventEmitter()
  proc.requests = []
  proc.kill = () => { proc.killed = true }
  proc.stdout = new EventEmitter()
  proc.stdin = Object.assign(new EventEmitter(), {end(){}, write(line) {
    proc.requests.push(JSON.parse(line))
    if (autoDrain) queueMicrotask(() => proc.stdin.emit('drain'))
    return false // simulated backpressure, not permission to send a second time
  }})
  proc.answer = (payload, request = proc.requests.at(-1)) => {
    const result = request.method === 'initialize' ? {serverInfo:payload || serverInfo} :
      {content:[{text:JSON.stringify(payload)}]}
    proc.stdout.emit('line', JSON.stringify({id:request.id, result}))
  }
  return proc
}
async function host(options) {
  const children = []
  const start = await loadHost((bin, args) => {
    assert.ok(!args.includes('8770') && !args.includes('8771'))
    const proc = child()
    proc.args = args
    children.push(proc)
    return proc
  },options)
  return {start, children}
}

test('full host errors retain long diagnostics without requesting an unavailable reply_mode', async () => {
  const {start, children} = await host()
  const diagnostic = '诊断'.repeat(7000) + 'END'
  for (const compactReplies of [false, true]) {
    const cur = start({compactReplies})
    try {
      assert.equal('reply_mode' in cur.figure_check.parameters, compactReplies)
      const result = assert.rejects(cur.figure_check.execute({}, exec), e => {
        assert.equal(e.message.includes(diagnostic), !compactReplies)
        assert.equal(e.message.includes('reply_mode=full'), compactReplies)
        return true
      })
      const proc = children.at(-1)
      proc.answer()
      await tick()
      proc.answer({ok:false, error:diagnostic})
      await result
    } finally {
      cur.dispose()
    }
  }
})

test('a first headless drawing request overlaps startup and shares one transport', async () => {
  for (const name of ['figure_create', 'figure_data_pair', 'figure_templates']) {
    const {start, children} = await host()
    const cur = start()
    assert.equal(children.length, 0)
    const first = cur[name].execute({}, {})
    const next = cur.figure_journals.execute({}, {})
    assert.equal(children.length, 1)
    const p = children[0]
    assert.ok(p.args[0].endsWith(name === 'figure_templates' ? 'server.py' : 'draw_start.py'))
    assert.deepEqual(p.requests.map(r => r.method), ['initialize'])
    p.answer()
    await tick()
    assert.deepEqual(p.requests.slice(1).map(r => r.params.name), [name, 'figure_journals'])
    for (const r of p.requests.slice(1)) p.answer({ok:true}, r)
    await Promise.all([first, next])
    cur.dispose()
  }
})

test('dispose settles in-flight calls, stale output/exit cannot touch a fresh process', async () => {
  const {start, children} = await host()
  const old = start()
  const first = assert.rejects(old.figure_templates.execute({},exec), /已卸载/)
  const a = children[0]
  a.answer()
  await tick()
  assert.equal(a.requests[1].method,'tools/call')
  old.dispose()
  await first
  assert.ok(a.killed)
  const current = start()
  const left = current.figure_templates.execute({},exec)
  const right = current.figure_journals.execute({},exec)
  assert.equal(children.length,2)
  const b = children[1]
  a.emit('exit',0)
  a.emit('error',Error('late'))
  b.answer()
  await tick()
  assert.equal(b.requests.length,3)
  a.answer({ok:true, from:'stale'})
  b.answer({ok:true, from:'right'},b.requests[2])
  b.answer({ok:true, from:'left'},b.requests[1])
  assert.equal((await left).from,'left')
  assert.equal((await right).from,'right')
  await assert.rejects(old.figure_templates.execute({},exec), /已卸载/)
  assert.equal(children.length,2)
  current.dispose()
})

test('stdout closure during init settles all callers, next explicit call starts once', async () => {
  const {start, children} = await host()
  const current = start()
  const go = () => current.figure_templates.execute({},exec)
  const tasks = [go(),go()].map(p => assert.rejects(p,/输出已关闭/))
  children[0].stdout.emit('close')
  await Promise.all(tasks)
  assert.equal(children.length,1)
  const retry = go()
  children[1].answer()
  await tick()
  children[1].answer({ok:true})
  assert.ok((await retry).ok)
  current.dispose()
})

test('input errors, write failures and timeouts settle requests and never resend', async () => {
  for (const kind of ['stdin','throw','callback','stdout','timeout']) {
    const p = child()
    let writes = 0
    p.stdin.write = (_,done) => {
      writes++
      if (kind==='throw') throw Error('write failed')
      if (kind==='callback') queueMicrotask(()=>done(Error('write failed')))
      return false
    }
    const t = createTransport(p,p.stdout,{requestMs:15})
    const task = assert.rejects(t.request('tools/call',{}),e=>e.code==='FIGURE_RPC_INTERRUPTED')
    if (kind==='stdin' || kind==='stdout') p[kind].emit('error',Error('pipe'))
    await task
    assert.equal(writes,1)
    assert.ok(p.killed && t.closed)
  }
})

test('backpressure holds FIFO requests, bounds admission and never resends accepted writes', async () => {
  const p = child({autoDrain:false})
  const t = createTransport(p,p.stdout,{maxPending:3})
  try {
    const task = i => t.request('tools/call',{i})
    const a = task(1), b = task(2), c = task(3)
    await assert.rejects(task(4), err => err.code === 'FIGURE_RPC_BUSY')
    assert.equal(p.stdin.listenerCount('drain'),1)
    assert.equal(p.requests.length,1)
    // Even matching IDs cannot settle a request not yet sent.
    p.stdout.emit('line',JSON.stringify({id:2,result:'stale'}))
    p.stdin.emit('drain')
    assert.equal(p.requests.length,2)
    assert.equal(p.stdin.listenerCount('drain'),1)
    p.stdin.emit('drain')
    assert.deepEqual(p.requests.map(r=>r.params.i),[1,2,3])
    for (const req of [...p.requests].reverse()) p.answer(req.params.i,req)
    assert.deepEqual((await Promise.all([a,b,c])).map(v=>JSON.parse(v.content[0].text)),[1,2,3])
    p.stdin.emit('drain')
    const fresh = task(5)
    p.answer(5)
    await fresh
    assert.deepEqual(p.requests.map(r=>r.params.i),[1,2,3,5])
  } finally { t.stop('test complete') }
  assert.equal(p.stdin.listenerCount('drain'),0)
})

test('queue counts UTF-8 bytes, releases capacity on drain and permits one large direct upload', async () => {
  const p = child({autoDrain:false})
  const t = createTransport(p,p.stdout,{maxQueuedBytes:256})
  try {
    const send = value => t.request('tools/call',{value})
    const large = '图'.repeat(100)
    const first = send(large), second = send('x'.repeat(100))
    await assert.rejects(send('y'.repeat(100)), /FIGURE_RPC_BUSY/)
    p.stdin.emit('drain')
    await assert.rejects(send(large), /FIGURE_RPC_BUSY/)
    const third = send('z'.repeat(100))
    p.stdin.emit('drain')
    assert.equal(p.requests.length,3)
    for (const req of p.requests) p.answer('ok',req)
    await Promise.all([first,second,third])
  } finally { t.stop('test complete') }
})

test('an unsent timeout frees admission, bytes and write ownership without killing the backend', async () => {
  const p = child({autoDrain:false})
  const t = createTransport(p,p.stdout,{requestMs:30, maxPending:1, maxQueuedBytes:160})
  const save = () => guardedCall('figure_save_project',
    {path:'unsent.figureproj.json', doc:{id:1}}, exec, args => t.request('tools/call', args))
  try {
    const first = t.request('tools/call', {})
    p.answer('ok')
    await first
    await assert.rejects(save(), {code:'FIGURE_RPC_NOT_SENT'})
    assert.equal(t.closed, false)
    assert.equal(p.requests.length, 1)
    const retry = save()
    p.stdin.emit('drain')
    assert.deepEqual(p.requests.map(r => r.id), [1,3])
    p.answer('ok')
    await retry
  } finally { t.stop('done') }
  assert.equal(p.stdin.listenerCount('drain'),0)
})

test('a delayed drain skips expired writes and preserves fresh calls in FIFO order', async ctx => {
  let now = 0
  ctx.mock.method(performance, 'now', () => now)
  const p = child({autoDrain:false})
  const t = createTransport(p,p.stdout,{requestMs:10000})
  try {
    const first = t.request('tools/call', {})
    p.answer('ok')
    await first
    const save = guardedCall('figure_save_project', {path:'expired.figureproj.json', doc:{id:1}},
      exec, args => t.request('tools/call',args))
    const rejected = assert.rejects(save, {code:'FIGURE_RPC_NOT_SENT'})
    now = 6000
    const later = [t.request('tools/call',{n:3}), t.request('tools/call',{n:4})]
    now = 10000
    p.stdin.emit('drain')
    assert.deepEqual(p.requests.map(r => r.id), [1,3])
    p.answer(3)
    p.stdin.emit('drain')
    assert.deepEqual(p.requests.map(r => r.id), [1,3,4])
    p.answer(4)
    await Promise.all([rejected,...later])
    assert.equal(t.closed, false)
  } finally { t.stop('done') }
})

test('an overdue issued write wins over a delayed drain, reply or new direct write', async ctx => {
  let now = 0
  ctx.mock.method(performance, 'now', () => now)
  for (const event of ['drain','reply','direct']) {
    now = 0
    const p = child({autoDrain:false})
    const t = createTransport(p,p.stdout,{requestMs:10000})
    const save = i => guardedCall('figure_save_project',
      {path:'overdue-'+event+i+'.figureproj.json',doc:{id:i}}, exec, args => t.request('tools/call',args))
    try {
      const issued = assert.rejects(save(1), {code:'FIGURE_WRITE_UNCONFIRMED'})
      if (event === 'direct') p.stdin.emit('drain')
      now = event === 'direct' ? 10000 : 6000
      const unsent = assert.rejects(save(2), {code:'FIGURE_RPC_NOT_SENT'})
      now = 10000
      if (event === 'reply') p.answer('late')
      p.stdin.emit('drain')
      assert.equal(t.closed,true)
      assert.deepEqual(p.requests.map(r => r.id),[1])
      assert.equal(p.stdin.listenerCount('drain'),0)
      await Promise.all([issued,unsent])
    } finally { t.stop('done') }
  }
})

test('a completed earlier deadline cannot interrupt a newer write', async ctx => {
  let now = 0
  ctx.mock.method(performance, 'now', () => now)
  const p = child({autoDrain:false})
  const t = createTransport(p,p.stdout,{requestMs:10000})
  try {
    const a = t.request('tools/call',{})
    now = 6000
    const b = t.request('tools/call',{})
    p.answer('ok')
    await a
    now = 10000
    p.stdin.emit('drain')
    assert.deepEqual(p.requests.map(r => r.id),[1,2])
    p.answer('ok')
    await b
    assert.equal(t.closed,false)
  } finally { t.stop('done') }
})

test('internal and malformed RPC errors retain write protection, invalid parameters do not', async () => {
  for (const [kind,reply] of [
    ['internal',{error:{code:-32603,message:'serialization failed'}}],
    ['malformed',{error:{}}],
    ['conflicting',{result:{},error:{code:-32602,message:'invalid params'}}],
    ['params',{error:{code:-32602,message:'invalid params'}}],
  ]) {
    const p = child({autoDrain:false})
    const t = createTransport(p,p.stdout)
    const save = send => guardedCall('figure_save_project',
      {path:'rpc-'+kind+'.figureproj.json',doc:{id:1}}, exec, send)
    try {
      const task = save(args => t.request('tools/call',args))
      p.stdout.emit('line',JSON.stringify({jsonrpc:'2.0',id:1,...reply}))
      if (kind === 'params') {
        await assert.rejects(task,/invalid params/)
        assert.ok(await save(async () => true))
      } else {
        const first = await task.catch(e => e)
        assert.equal(first.code,'FIGURE_WRITE_UNCONFIRMED')
        assert.ok(first.operation_id)
        await assert.rejects(save(() => assert.fail('unguarded retry')),
          e => e.operation_id === first.operation_id)
      }
    } finally { t.stop('done') }
  }
})

test('interruption protects issued writes only, discards queued requests and ignores late drain', async () => {
  for (const event of ['dispose','timeout','error']) {
    const p = child({autoDrain:false})
    const t = createTransport(p,p.stdout,{requestMs:30})
    const save = (i,send) => guardedCall('figure_save_project',
      {path:'pressure-'+event+i+'.figureproj.json',doc:{id:i}},exec,send)
    const req = args => t.request('tools/call',args)
    const one = assert.rejects(save(1,req),err=>err.code==='FIGURE_WRITE_UNCONFIRMED')
    const two = assert.rejects(save(2,req),err=>err.code==='FIGURE_RPC_NOT_SENT')
    if (event==='dispose') t.stop('disposed')
    if (event==='error') p.stdin.emit('error',Error('pipe failed'))
    await Promise.all([one,two])
    assert.equal(p.stdin.listenerCount('drain'),0)
    p.stdin.emit('drain')
    assert.equal(p.requests.length,1)
    await assert.rejects(save(1,async()=>true),/FIGURE_WRITE_UNCONFIRMED/)
    assert.ok(await save(2,async()=>true))
  }
})

test('unconfirmed writes survive a reload, require a matching single-use receipt', async () => {
  const {start, children} = await host()
  const old = start()
  const args = {path:'test-uncertain.figureproj.json',doc:{id:'demo'}}
  const first = old.figure_save_project.execute(args,exec)
  const a = children[0]
  a.answer()
  await tick()
  assert.equal(a.requests.length,2)
  const rejection = first.catch(e=>e)
  old.dispose()
  const error = await rejection
  assert.equal(error.code,'FIGURE_WRITE_UNCONFIRMED')
  assert.equal(error.retry_unchanged,false)
  const current = start()
  const retry = current.figure_save_project.execute(args,exec)
  const b = children[1]
  b.answer()
  await assert.rejects(retry,e=>e.operation_id===error.operation_id)
  await assert.rejects(current.figure_save_project.execute({...args,retry_after_check:'unknown'},exec),/未自动重试/)
  assert.equal(b.requests.length,1)
  const confirmed = {...args,retry_after_check:error.operation_id}
  const save = current.figure_save_project.execute(confirmed,exec)
  await tick()
  assert.deepEqual(b.requests[1].params.arguments,args)
  b.answer({ok:true,project_sha256:'a'.repeat(64)})
  assert.ok((await save).ok)
  await assert.rejects(current.figure_save_project.execute(confirmed,exec),/FIGURE_RECEIPT_INVALID/)
  assert.equal(b.requests.length,2)
  current.dispose()
})

test('incomplete backend receipt and failed viewer acknowledgment block blind retries', async () => {
  const {start,children} = await host()
  const cur=start()
  for (const [name,params,reply] of [
    ['figure_export',{format:'svg',out_path:'bad-receipt.svg'},{}],
    ['figure_open_viewer',{doc:{id:'a'}},{ok:false,error:'unknown',error_code:'VIEWER_WRITE_UNCONFIRMED'}],
  ]) {
    const task = cur[name].execute(params,exec)
    const p=children[0]
    if (p.requests.length===1) p.answer()
    await tick()
    p.answer(reply)
    await assert.rejects(task,/FIGURE_WRITE_UNCONFIRMED/)
    const count=p.requests.length
    await assert.rejects(cur[name].execute(params,exec),/FIGURE_WRITE_UNCONFIRMED/)
    assert.equal(p.requests.length,count)
  }
  cur.dispose()
})

test('a concurrent duplicate is blocked but independent default formats are permitted', async () => {
  const run = format => guardedCall('figure_export',{doc:{id:'doc-x'},format},exec,async () => tick())
  const a = run('pdf'), b = run('svg')
  await assert.rejects(run('pdf'),/FIGURE_WRITE_PENDING/)
  await Promise.all([a,b])
})

const interrupted = async () => {
  throw Object.assign(new Error('lost reply'), {code:'FIGURE_RPC_INTERRUPTED'})
}

test('a lost default export cannot be repeated through the generated filename or vice versa', async () => {
  const doc = {title:'.实验 / alpha__',canvas:{width_mm:120.1234,height_mm:90,dpi:96}}
  for (const [format, ext] of [['SVG','svg'], ['jpeg','jpg'], ['tiff','tiff'], ['pdf','pdf']]) {
    const args = {doc,format,dpi:300}
    const dest = './实验_alpha_120.123x90mm_300dpi.' + ext
    const explicit = {...args, out_path:dest}
    const first = await guardedCall('figure_export',args,exec,interrupted).catch(e=>e)
    assert.equal(first.code,'FIGURE_WRITE_UNCONFIRMED')
    const deny = () => assert.fail('duplicate write')
    await assert.rejects(guardedCall('figure_export',explicit,exec,deny),
      err => err.operation_id === first.operation_id)
    for (const out_path of [dest.replace('300dpi','96dpi'), dest.replace('90mm','99mm'), 'sub/' + dest]) {
      assert.ok(await guardedCall('figure_export',{...args,out_path},exec,async()=>true))
    }
    if (format === 'jpeg') {
      assert.ok(await guardedCall('figure_export',{...args,out_path:dest + 'extra.jpeg'},exec,async()=>true))
    }
    await guardedCall('figure_export',{...explicit,retry_after_check:first.operation_id},exec,async()=>true)
    const second = await guardedCall('figure_export',explicit,exec,interrupted).catch(e=>e)
    await assert.rejects(guardedCall('figure_export',args,exec,deny),
      err => err.operation_id === second.operation_id)
    await guardedCall('figure_export',{...args,retry_after_check:second.operation_id},exec,async()=>true)
  }
})

test('a scoped export guards the rendered page size without blocking different destinations', async () => {
  const doc = {id:'panels',elements:[{id:'p-1',type:'panel'}]}
  const args = {doc,format:'png',panel_id:'p-1'}
  const generated = {...args,out_path:'panels_panel-p-1_54.2x70.123mm_300dpi.png'}
  const miss = () => assert.fail('ambiguous panel write resent')
  const first = await guardedCall('figure_export',args,exec,interrupted).catch(e=>e)
  await assert.rejects(guardedCall('figure_export',generated,exec,miss),/FIGURE_WRITE_UNCONFIRMED/)
  assert.ok(await guardedCall('figure_export',{...args,out_path:'other.png'},exec,async()=>true))
  await guardedCall('figure_export',{...args,retry_after_check:first.operation_id},exec,async()=>true)
  const second = await guardedCall('figure_export',generated,exec,interrupted).catch(e=>e)
  await assert.rejects(guardedCall('figure_export',args,exec,miss),/FIGURE_WRITE_UNCONFIRMED/)
  await guardedCall('figure_export',{...generated,retry_after_check:second.operation_id},exec,async()=>true)
})

test('a different document or revision must be confirmed separately and may then be written', async () => {
  const a = {doc:{id:'A', title:'original'},path:'separate.figureproj.json'}
  const b = {...a,doc:{id:'B',title:'replacement'}}
  const revised = {...a,doc:{id:'A',title:'updated'}}
  const save = (args, send) => guardedCall('figure_save_project',args,exec,send)
  const initial = await save(a,interrupted).catch(e=>e)
  const miss = () => assert.fail('unexpected write')
  const stale = {...b,retry_after_check:initial.operation_id}
  const changed = await save(stale,miss).catch(e=>e)
  assert.equal(changed.code,'FIGURE_WRITE_UNCONFIRMED')
  assert.notEqual(changed.operation_id,initial.operation_id)
  await assert.rejects(save({...revised,retry_after_check:initial.operation_id},miss),/FIGURE_WRITE_UNCONFIRMED/)
  await assert.rejects(save({...b,path:'different.figureproj.json',retry_after_check:initial.operation_id},miss),
    /FIGURE_RECEIPT_INVALID/)
  const pending = await save(b,miss).catch(e=>e)
  const confirmed = {...b,retry_after_check:pending.operation_id}
  await assert.rejects(save(confirmed,async()=>{throw new Error('validation failed')}),/validation failed/)
  await assert.rejects(save(confirmed,miss),/FIGURE_WRITE_UNCONFIRMED/)
  const fresh = await save(b,miss).catch(e=>e)
  assert.notEqual(fresh.operation_id,pending.operation_id)
  assert.deepEqual(await save({...b,retry_after_check:fresh.operation_id},async p=>p),b)
  await assert.rejects(save({...b,retry_after_check:fresh.operation_id},miss),/FIGURE_RECEIPT_INVALID/)
})

test('a late viewer probe cannot start anything after unload', async () => {
  let respond
  const {start,children}=await host({http:{get(_,cb){respond=cb;return new EventEmitter()}}})
  const cur=start({startViewer:true})
  cur.dispose()
  const res=Object.assign(new EventEmitter(),{setEncoding(){},statusCode:200})
  respond(res)
  res.emit('data', JSON.stringify({...serverInfo,ok:true}))
  res.emit('end')
  await tick()
  assert.equal(children.length,0)
})

test('old or unidentifiable viewer remains untouched; incompatible backend never receives a tool call', async () => {
  assert.ok(serverInfo.build_id)
  assert.equal(buildWarning(serverInfo,serverInfo),null)
  assert.match(buildWarning(serverInfo,{version:serverInfo.version}), /缺少构建标识/)
  const other={...serverInfo,build_id:'0'.repeat(20)}
  const {start,children}=await host({http:{get(_,cb) {
    const res=Object.assign(new EventEmitter(),{setEncoding(){},statusCode:200})
    cb(res)
    res.emit('data',JSON.stringify({...other,ok:true}))
    res.emit('end')
    return new EventEmitter()
  }}})
  const cur=start({startViewer:true})
  const request=cur.figure_templates.execute({},exec)
  await tick()
  assert.equal(children.length,1)
  const p=children[0]
  assert.ok(!p.args.includes('--viewer'))
  assert.ok(cur.warnings.some(w=>w.includes(other.build_id) && w.includes(serverInfo.build_id)))
  p.answer(other)
  await assert.rejects(request,/MCP 后端与宿主不匹配/)
  assert.equal(p.requests.length,1)
  assert.ok(p.killed)
  cur.dispose()
})

test('bridge ownership survives delayed listening, errors and cleanup from a previous plugin', async () => {
  const servers=[]
  const http={createServer(){
    const s=Object.assign(new EventEmitter(), {
      listen(port,ip,cb){assert.equal(port,8792);this.ready=cb},
      close(){this.closed=true;this.emit('close')},
    })
    servers.push(s)
    return s
  }}
  const ctx=vm.createContext({console:{error(){}}})
  const entry=new vm.SourceTextModule(readFileSync(new URL('../llm-bridge.js',import.meta.url),'utf8'),{context:ctx})
  await entry.link(id=>{
    const exports=id==='node:http'?{default:http}:{log(){}}
    return new vm.SyntheticModule(Object.keys(exports),function(){
      for (const [k,v] of Object.entries(exports)) this.setExport(k,v)
    },{context:ctx})
  })
  await entry.evaluate()
  const {startLlmBridge:start,closeLlmBridge:stop,getLlmBridgeUrl:url}=entry.namespace
  const a={llmBridgePort:8792}, b={...a}, deps={callLlm(){}}
  const old=start({llm:{}},a,deps), fresh=start({llm:{}},b,deps)
  servers[1].ready()
  servers[0].ready()
  servers[0].emit('error',Error('late'))
  stop(a)
  assert.equal(await old,false)
  assert.equal(await fresh,true)
  assert.ok(!servers[1].closed)
  assert.equal(url(a),'')
  assert.equal(url(b),'http://127.0.0.1:8792')
  stop(b)
  assert.ok(servers[1].closed)
})
