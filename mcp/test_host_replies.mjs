import test from 'node:test'
import './lib/ops.js'
import { AsyncLocalStorage } from 'node:async_hooks'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createHostReplies, decodeHostPayload, hasReplyMode, queryElements, toolFailure } from './host-replies.mjs'
import { hostDescription, hostParameterDescription, selectHostTools } from './host-catalog.mjs'

test('normalize signed numeric zero only for DSH lossless JSON validation', () => {
  const raw = '{"rows":[[-0.0,-1e-12],[-0,0.123],[-0.000E+2,-0.010]],"raw":"-0.000, 1.267e-6"}'
  assert.deepEqual(decodeHostPayload(raw), {rows:[[0,-1e-12],[0,.123],[0,-.01]],raw:'-0.000, 1.267e-6'})
  assert.deepEqual(decodeHostPayload('{"text":"-0.5","value":-0.004}'), {text:'-0.5',value:-.004})
})

const A = {agent: {id: 'shared', session: {id: 'A'}}}
const B = {agent: {id: 'shared', session: {id: 'B'}}}
const rows = [[1, -1.5], [2, -2.5]]
const table = {columns: ['x', 'y'], rows}
const doc = {id: 'doc1', canvas: {width_mm: 183}, elements: [
  {id: 'e1', type: 'chart', chart: {mapping: {x: 'x', y: 'y'}, data: {inline: table}}}
], history: [{rev: 0, checkpoint: {table}}]}

// Mirrors the DSH execution pipeline. The returned value is a detached copy,
// while each invocation has its own frozen arguments, even for identical inputs.
function send(host, name, value, params = {}, exec = A) {
  const args = Object.freeze({...params})
  const result = host.prepare(name, args, exec, value)
  const detached = Object.freeze(structuredClone(result))
  return JSON.parse(host.render(args, detached)[0].text)
}

test('detached host result is compact, lossless and independently editable', () => {
  const host = createHostReplies()
  const args = Object.freeze({})
  const payload = {ok: true, doc}
  assert.equal(host.prepare('figure_create_chart', args, A, payload), payload)
  const reply = JSON.parse(host.render(args, structuredClone(payload))[0].text)
  assert.deepEqual(Object.keys(reply.doc), ['figure_ref'])
  assert.equal(reply.overview.elements[0].chart.rows, 2)
  assert.equal(reply.overview.elements[0].chart.mapping.y, 'y')
  assert.equal(reply.overview.revision, 0)
  assert.ok(!JSON.stringify(reply).includes('checkpoint'))
  const edited = host.expand({doc:reply.doc, reply_mode:'full'}, A)
  assert.deepEqual(edited, {doc})
  edited.doc.elements[0].chart.data.inline.rows[0][1] = -4
  const branch = send(host, 'figure_apply_edits', edited)
  assert.notEqual(branch.doc.figure_ref, reply.doc.figure_ref)
  assert.deepEqual(host.expand({doc:branch.doc}, A), edited)
  assert.deepEqual(host.expand({doc:reply.doc}, A), {doc})
  assert.equal(payload.doc.elements[0].chart.data.inline.rows[0][1], -1.5)
})

test('a chart appended beyond the overview limit is immediately addressable', () => {
  const host = createHostReplies()
  const labels = Array.from({length:65},(_,i)=>({id:'txt'+i,type:'text',text:'label'}))
  const charts = Array.from({length:63},(_,i)=>({...doc.elements[0],id:'chart'+i}))
  for (const prefix of [labels.slice(0,59), labels, charts]) {
    const elements = [...prefix,{id:'panel',type:'panel'},doc.elements[0]]
    const original = structuredClone(elements)
    const reply = send(host,'figure_create_chart',{doc:{...doc,elements}})
    assert.equal(reply.overview.elements.length,60)
    assert.equal(reply.overview.elements.at(-1).id,'e1')
    assert.equal(reply.overview.omitted_elements,elements.length-60)
    assert.deepEqual(host.expand({doc:reply.doc},A).doc.elements,original)
    assert.deepEqual(elements,original)
    assert.ok(reply.doc_hint.includes('figure_lineage'))
  }
})

test('current-element search pages duplicate labels, finds hidden axes and keeps rows private', () => {
  const labels = Array.from({length:73}, (_,i) => ({
    id:'label'+i, type:'text', text:'ΔTm −6.5 °C', transform:{x:i,y:2}, parent_id:'p',
  }))
  const chart = structuredClone(doc.elements[0])
  chart.chart.axes = {title:'Current (mA)', xLabel:'old axis'}
  chart.chart.characterization = {x_label:'Binding energy (eV)'}
  const input = {...doc, elements:[...labels,chart,{id:'last',type:'chart',chart:{axes:{y2:{label:'Secondary (V)'}}}}]}
  const host = createHostReplies({maxEntries:1})
  const ref = send(host,'figure_load_project',{doc:input}).doc
  const find = query => queryElements(host.expand({doc:ref},A,'figure_anchors').doc,query)
  const ids = []
  let offset = 0
  do {
    const page = find({type:'text',text:'−6.5',offset})
    assert.equal(page.total,73)
    assert.equal(page.revision,0)
    assert.equal(page.elements[0].transform.x,offset)
    assert.equal(page.elements[0].parent_id,'p')
    ids.push(...page.elements.map(e => e.id))
    offset = page.next_offset
  } while (offset != null)
  assert.deepEqual(ids,labels.map(e => e.id))
  assert.deepEqual(find({id:'label72'}).elements,[labels[72]])
  assert.equal(find({text:'mA',type:'text'}).total,0)
  assert.equal(find({text:'MA'}).total,0)
  assert.equal(find({text:'old axis'}).total,0)
  const found = find({text:'energy (eV)',type:'chart'})
  assert.deepEqual(found.elements, [{id:'e1',type:'chart',title:'Current (mA)',xLabel:'Binding energy (eV)'}])
  assert.deepEqual(find({text:'Current (mA)'}),found)
  assert.equal(find({text:'Secondary (V)'}).elements[0].id,'last')
  assert.equal(find({text:'-1.5'}).total,0)
  assert.deepEqual(host.expand({doc:ref},A).doc,input)
})

test('search matches beyond the preview, supports exact detail and rejects invalid filters', () => {
  const text = 'x'.repeat(159) + '🧪' + 'y'.repeat(39) + 'target' + 'z'.repeat(220)
  const input = {...doc,elements:[{id:'a',type:'text',text}],history:[{rev:4,text:'deleted'}]}
  for (const query of [{},{text:'target'}]) {
    const [hit] = queryElements(input,query).elements
    assert.equal(hit.truncated,true)
    assert.ok(hit.text.includes('🧪'))
    if (query.text) assert.ok(hit.text.includes(query.text))
  }
  assert.equal(queryElements(input,{id:'a'}).elements[0].text,text)
  assert.equal(queryElements(input,{text:'deleted'}).total,0)
  assert.equal(queryElements(input,{offset:99}).next_offset,null)
  for (const q of [null,[],false,{type:2},{id:''},{text:' '},{typo:'label'},{offset:-1},{offset:1.5},{offset:null}]) {
    assert.throws(() => queryElements(input,q),/element_query/)
  }
})

test('large reference edits show their exact targets without changing complete snapshots', () => {
  const host = createHostReplies()
  const labels = Array.from({length:70}, (_,i) => ({id:'t'+i,type:'text',text:'label'}))
  const input = {...doc, elements:[...labels,doc.elements[0],{id:'last',type:'chart'}]}
  const ref = send(host,'figure_create',{doc:input}).doc
  const ops = [{op:'set_chart_properties',targets:['e1']},{op:'set_text',targets:['t62','t62']}]
  const edit = params => send(host,'figure_apply_edits',{doc:input},{doc:ref,ops,...params})
  const result = edit()
  assert.equal(result.overview.scope,'edit_targets')
  assert.equal(result.overview.omitted_elements,70)
  assert.deepEqual(result.overview.elements.map(e=>e.id),['t62','e1'])
  assert.match(result.doc_hint,/figure_anchors.*element_query/)
  assert.deepEqual(host.expand({doc:result.doc},A).doc,input)
  assert.deepEqual(edit({reply_mode:'full'}),{doc:input})
  for (const params of [{doc:input},{ops:[...ops,{op:'delete',targets:['e1']}]},
    {ops:[{op:'set_text',targets:['@anchor']}]},{ops:[{op:'set_text',targets:labels.map(e=>e.id)}]}]) {
    const fallback = edit(params).overview
    assert.equal(fallback.elements.length,60)
    assert.equal(fallback.elements.at(-1).id,'last')
    assert.equal(fallback.scope,undefined)
  }
})

test('a successful small-canvas reference edit keeps targets, warnings, revision and full source access', () => {
  const host = createHostReplies()
  const labels = Array.from({length:6}, (_,i)=>({id:'t'+i,type:'text',text:'ΔTm = −6.50 °C'}))
  const input = {...doc,elements:[...labels,doc.elements[0]]}
  const first = send(host,'figure_load_project',{doc:input,ok:true})
  assert.equal(first.overview.omitted_elements,0)
  const ops = [{op:'set_chart_properties',targets:['e1'],properties:{axes:{yLabel:'Rate (mM/s)'}}},
    {op:'set_text',targets:['t2'],text:'Heading'}]
  const current = structuredClone(input)
  current.history.push({rev:1,ops})
  current.elements[2].text='Heading'
  current.elements.at(-1).chart.axes=ops[0].properties.axes
  const payload = {ok:true,doc:current,applied:2,errors:[],warnings:[{code:'PAIR_AXIS_REVIEW'}]}
  const args = {doc:first.doc,ops}
  const reply = send(host,'figure_apply_edits',payload,args)
  assert.equal(reply.overview.scope,'edit_targets')
  assert.equal(reply.overview.element_count,7)
  assert.equal(reply.overview.omitted_elements,5)
  assert.equal(reply.overview.revision,1)
  assert.deepEqual(reply.overview.elements.map(e=>e.id),['t2','e1'])
  assert.equal(reply.overview.elements[0].text,'Heading')
  assert.equal(reply.overview.elements[1].chart.axes.yLabel,'Rate (mM/s)')
  assert.deepEqual(reply.warnings,payload.warnings)
  assert.match(reply.doc_hint,/figure_anchors.*element_query/)
  const restored = host.expand({doc:reply.doc},A).doc
  assert.deepEqual(restored,current)
  assert.deepEqual(queryElements(restored,{id:'t5'}).elements,[labels[5]])
  assert.deepEqual(host.expand({doc:first.doc},A).doc,input)
  assert.deepEqual(send(host,'figure_apply_edits',payload,{...args,reply_mode:'full'}),payload)
})

test('do not narrow failed, ambiguous, raw, partial or nearly complete small edits', () => {
  const host = createHostReplies()
  const elements = Array.from({length:6},(_,i)=>({id:'t'+i,type:'text',text:'x'}))
  const input = {...doc,elements}
  const ref = send(host,'figure_create',{doc:input}).doc
  const op = {op:'set_text',targets:['t1'],text:'x'}
  const payload = {doc:input,ok:true,applied:1,errors:[]}
  for (const [args, extra] of [
    [{doc:input}], [{doc:{figure_ref:'stale'}}], [{},{doc:{...input,id:'other'}}],
    [{},{ok:false,errors:['failed']}], [{},{applied:0}], [{ops:[op,op]}],
    [{ops:[{...op,targets:['@note']}]}], [{ops:[{...op,targets:[{kind:'all'}]}]}],
    [{ops:[{...op,targets:['t2','missing']}]}], [{ops:[{...op,targets:['t0','t1','t2']}]}],
    [{ops:[op,{op:'delete',targets:['t1']}]},{applied:2}]
  ]) {
    const result = send(host,'figure_apply_edits',{...payload,...extra},{doc:ref,ops:[op],...args})
    assert.equal(result.overview.scope,undefined)
    assert.deepEqual(result.overview.elements,elements)
    assert.deepEqual(result.errors,extra?.errors || [])
  }
})

test('references reject other sessions, other kinds, mixed edits and disposed instances', () => {
  const host = createHostReplies()
  const args = {doc:send(host, 'figure_create', {doc}).doc}
  for (const exec of [B, null]) assert.throws(() => host.expand(args, exec), /FIGURE_REF_EXPIRED.*figure_load_project.*expected_sha256/)
  assert.throws(() => host.expand({data:{inline:args.doc}}, A), /FIGURE_REF_EXPIRED/)
  assert.throws(() => host.expand({doc:{...args.doc, title:'new'}}, A), /FIGURE_REF_INVALID/)
  assert.throws(() => host.expand({doc:{figure_ref:3}}, A), /FIGURE_REF_INVALID/)
  assert.throws(() => createHostReplies().expand(args, A), /FIGURE_REF_EXPIRED/)
  host.clear()
  assert.throws(() => host.expand(args, A), /FIGURE_REF_EXPIRED/)
})

test('rendering the same earlier result cannot displace the active draft or renew its idle lease', () => {
  let now = 0
  const host = createHostReplies({maxEntries:2, idleMs:10, clock:()=>now})
  const args = Object.freeze({})
  const payload = host.prepare('figure_create',args,A,{ok:true,doc})
  const render = () => JSON.parse(host.render(args,structuredClone(payload))[0].text)
  const old = render()
  now = 2
  const draft = send(host,'figure_apply_edits',{doc:{...doc,title:'latest'}},{doc:old.doc})
  now = 9
  for (let i=0; i<26; i++) assert.deepEqual(render(),old)
  assert.equal(host.expand({doc:draft.doc},A).doc.title,'latest')
  now = 10
  const stale = render()
  assert.equal(stale.reference_unavailable.reason,'expired')
  assert.match(stale.reference_unavailable.next_action,/figure_load_project.*expected_sha256/)
  assert.ok(!('doc' in stale))
  assert.throws(()=>host.expand({doc:old.doc}, A),/FIGURE_REF_EXPIRED/)
  assert.equal(host.expand({doc:draft.doc},A).doc.title,'latest')
})

test('a delayed first display cannot displace a newer draft at either capacity limit', () => {
  const older = {...doc,title:'old'}
  const newer = {...doc,title:'new'} // Same document, revision and byte length.
  for (const limits of [{maxEntries:1}, {maxBytes:Buffer.byteLength(JSON.stringify(older))}]) {
    const host = createHostReplies({...limits,clock:()=>42})
    const args = Object.freeze({})
    const canonical = host.prepare('figure_apply_edits',args,A,{ok:true,doc:older})
    const latest = send(host,'figure_apply_edits',{ok:true,doc:newer})
    const render = () => JSON.parse(host.render(args,structuredClone(canonical))[0].text)
    const late = render()
    assert.equal(late.reference_unavailable.reason,'session_capacity')
    assert.match(late.reference_unavailable.next_action,/另存工程/)
    assert.ok(!('doc' in late))
    assert.deepEqual(canonical.doc,older)
    assert.deepEqual(host.expand({doc:latest.doc},A).doc,newer)
    assert.throws(()=>host.expand({doc:latest.doc},B),/FIGURE_REF_EXPIRED/)
    send(host,'figure_save_project',{ok:true,project_sha256:'c'.repeat(64)},{doc:latest.doc})
    assert.deepEqual(render(),late)
  }
})

test('delayed history can be read when space permits but never becomes the latest edit', () => {
  const host = createHostReplies({maxEntries:2,clock:()=>0})
  const args = Object.freeze({})
  const canonical = host.prepare('figure_apply_edits',args,A,{doc:{...doc,title:'old'}})
  const latest = send(host,'figure_apply_edits',{doc:{...doc,title:'new'}}).doc
  const old = JSON.parse(host.render(args,structuredClone(canonical))[0].text).doc
  assert.equal(host.expand({doc:old},A).doc.title,'old')
  const other = send(host,'figure_create',{doc:{...doc,id:'other'}}).doc
  assert.equal(host.expand({doc:other},A).doc.id,'other')
  assert.throws(()=>host.expand({doc:old},A),/FIGURE_REF_EXPIRED/)
  assert.equal(host.expand({doc:latest},A).doc.title,'new')
})

test('late first display neither renews an idle lease nor revives a result after its deadline', () => {
  for (const delay of [9,10]) {
    let now = 0
    const host = createHostReplies({idleMs:10,clock:()=>now})
    const args = Object.freeze({})
    const pending = host.prepare('figure_create',args,A,{doc})
    const render = () => JSON.parse(host.render(args,structuredClone(pending))[0].text)
    now = 5
    const current = send(host,'figure_create',{doc:{...doc,id:'other'}}).doc
    now = delay
    if (delay === 9) assert.ok(render().doc.figure_ref)
    now = 10
    assert.equal(render().reference_unavailable.reason,'expired')
    assert.equal(host.expand({doc:current},A).doc.id,'other')
  }
})

test('late compact rendering after clear never exposes raw drafts or tables and preserves receipts', () => {
  for (const [tool,key,value] of [
    ['figure_load_project','doc',doc],['figure_open_data','data',table],
    ['figure_open_instrument','table',table],
  ]) {
    for (const alreadyRendered of [false,true]) {
      const host = createHostReplies({maxEntries:1})
      const args = Object.freeze({})
      const input = {ok:true,[key]:value,...(key==='doc' ? {project_sha256:'a'.repeat(64)} : {})}
      const canonical = host.prepare(tool,args,A,structuredClone(input))
      const render = () => JSON.parse(host.render(args,structuredClone(canonical))[0].text)
      if (alreadyRendered) assert.ok(render()[key].figure_ref)
      host.clear()
      const active = send(host,'figure_create',{doc})
      const late = render()
      assert.equal(late.reference_unavailable.reason,'expired')
      assert.equal(late.reference_unavailable.field,key)
      assert.equal(late.project_sha256,input.project_sha256)
      assert.ok(!(key in late))
      assert.deepEqual(canonical,input)
      assert.deepEqual(host.expand({doc:active.doc},A).doc,doc)
    }
  }
})

test('repainting an evicted reference or failed admission does not admit an older snapshot', () => {
  const host = createHostReplies({maxEntries:1})
  const args = Object.freeze({})
  const payload = host.prepare('figure_open_data',args,A,{data:table})
  const render = () => JSON.parse(host.render(args,structuredClone(payload))[0].text)
  const old = render().data
  const active = send(host,'figure_create',{doc})
  assert.equal(render().reference_unavailable.reason,'expired')
  assert.throws(()=>host.expand({data:old},A),/FIGURE_REF_EXPIRED/)
  const denied = Object.freeze({})
  const copy = host.prepare('figure_open_data',denied,A,payload)
  const rerender = () => JSON.parse(host.render(denied,structuredClone(copy))[0].text)
  const original = rerender()
  assert.equal(original.reference_unavailable.reason,'session_capacity')
  send(host,'figure_save_project',{ok:true,project_sha256:'b'.repeat(64)},{doc:active.doc})
  assert.deepEqual(rerender(),original)
  assert.deepEqual(host.expand({doc:active.doc},A).doc,doc)
})

test('repainting an edit preserves its original scope and hash even after source eviction', () => {
  const host = createHostReplies({maxEntries:1})
  const hash = 'e'.repeat(64)
  const loaded = send(host,'figure_load_project',{ok:true,doc,project_sha256:hash})
  const ops = [{op:'set_text',targets:['e2'],text:'edit'}]
  const args = Object.freeze({doc:loaded.doc,ops})
  const elements = Array.from({length:6},(_,i)=>({type:'text',id:'e'+i,text:'edit'}))
  const input = {ok:true,applied:1,doc:{...doc,elements}}
  const payload = host.prepare('figure_apply_edits',args,A,input)
  const render = () => JSON.parse(host.render(args,structuredClone(payload))[0].text)
  const first = render()
  assert.equal(first.overview.scope,'edit_targets')
  assert.equal(first.base_project_sha256,hash)
  assert.throws(()=>host.expand({doc:loaded.doc},A),/FIGURE_REF_EXPIRED/)
  assert.deepEqual(render(),first)
})

test('an agent identifier alone is never a session credential', () => {
  const host = createHostReplies()
  const ref = send(host, 'figure_create', {doc}).doc
  for (const agent of [{id:'A'}, {sessionId:'A'}, {id:'A',session:{id:'  '}}]) {
    assert.throws(() => host.expand({doc:ref}, {agent}), /FIGURE_REF_EXPIRED/)
    assert.deepEqual(send(host,'figure_create',{doc},{},{agent}), {doc})
  }
  const resumed = {agent:{session:{id:'A'}}}
  assert.deepEqual(host.expand({doc:ref}, resumed), {doc})
})

test('idle expiry and count and byte limits evict least recently used snapshots', () => {
  for (const limits of [{maxEntries:2}, {maxBytes:Buffer.byteLength(JSON.stringify(doc))*2}]) {
    let now = 0
    const host = createHostReplies({...limits, idleMs:10, clock:()=>now})
    const make = () => ({doc:send(host, 'figure_create', {doc}).doc})
    const first = make(), second = make()
    now = 6
    host.expand(first, A)
    const third = make()
    assert.throws(() => host.expand(second, A), /FIGURE_REF_EXPIRED/)
    now = 11
    assert.deepEqual(host.expand(first, A), {doc})
    now = 16
    assert.throws(() => host.expand(third, A), /FIGURE_REF_EXPIRED/)
    assert.deepEqual(host.expand(first, A), {doc})
  }
  const large = send(createHostReplies({maxBytes:4}), 'figure_create', {doc})
  assert.equal(large.reference_unavailable.reason, 'size_limit')
  assert.ok(!('doc' in large))
})

test('a busy session cannot displace the other session’s last draft or read its contents', () => {
  const host = createHostReplies({clock:()=>100})
  const first = send(host,'figure_create',{doc})
  assert.equal(first.doc_state,'unsaved')
  assert.ok(!first.cache_warning)
  let latest
  for (let i=0; i<24; i++) {
    latest = send(host,'figure_create',{doc:{...doc,title:'B'+i}}, {},B)
    assert.ok(latest.doc)
    if (i===18) assert.match(latest.cache_warning,/figure_save_project/)
  }
  assert.throws(()=>host.expand({doc:first.doc},B), /FIGURE_REF_EXPIRED/)
  assert.deepEqual(host.expand({doc:first.doc},A),{doc})
  assert.equal(host.expand({doc:latest.doc},B).doc.title,'B23')
})

test('both active editors receive a fair share under count and byte pressure', () => {
  for (const limits of [{maxEntries:4},{maxBytes:Buffer.byteLength(JSON.stringify(doc))*4}]) {
    const host = createHostReplies({...limits, clock:()=>42})
    const edits = (exec) => Array.from({length:8},()=>send(host,'figure_apply_edits',{doc},{},exec).doc)
    const left = edits(A), right = edits(B)
    for (const [owner,refs] of [[A,left],[B,right]]) {
      for (const ref of refs.slice(-2)) assert.deepEqual(host.expand({doc:ref},owner),{doc})
      for (const ref of refs.slice(0,-2)) assert.throws(()=>host.expand({doc:ref},owner),/FIGURE_REF_EXPIRED/)
    }
  }
})

test('a failed table admission rolls back its eviction plan and keeps the draft', () => {
  const bytes = Buffer.byteLength(JSON.stringify(doc))
  const host = createHostReplies({maxBytes:bytes*3})
  const draft = send(host,'figure_create',{doc}).doc
  const ref = send(host,'figure_open_data',{data:table}).data
  const tableReply = length=>send(host,'figure_open_data',{data:{rows:[['x'.repeat(length)]]}})
  const blocked = tableReply(bytes*2)
  assert.equal(blocked.reference_unavailable.reason,'session_capacity')
  assert.match(blocked.reference_unavailable.next_action,/数据块/)
  const large = tableReply(bytes*4)
  assert.equal(large.reference_unavailable.reason,'size_limit')
  assert.ok(!('data' in large))
  assert.deepEqual(host.expand({data:ref}, A),{data:table})
  assert.deepEqual(host.expand({doc:draft}, A),{doc})
})

test('the newest draft survives a different session, a table or a saved copy despite an older read', () => {
  const saved = {ok:true,doc,project_sha256:'c'.repeat(64)}
  for (const [tool, value, exec] of [
    ['figure_create',{doc},B], ['figure_open_data',{data:table},A], ['figure_load_project',saved,A],
  ]) {
    const host=createHostReplies({maxEntries:2,clock:()=>0})
    const original=send(host,'figure_load_project',saved)
    const draft=send(host,'figure_apply_edits',{doc},{doc:original.doc})
    host.expand({doc:original.doc},A)
    const next=send(host,tool,value,{},exec)
    assert.ok(next.doc || next.data)
    assert.deepEqual(host.expand({doc:draft.doc},A),{doc})
    assert.throws(()=>host.expand({doc:original.doc},A),/FIGURE_REF_EXPIRED/)
  }
})

test('one unreferenced alarm frees idle snapshots, follows renewed leases and stops on clear', t => {
  let now = 0, armed = 0
  const alarms = new Map()
  const request = new AsyncLocalStorage()
  t.mock.method(Date, 'now', () => now)
  t.mock.method(globalThis, 'setTimeout', (fn, delay) => {
    assert.equal(request.getStore(), undefined)
    const timer = {unref() { this.detached = true; return this }}
    alarms.set(timer, {fn, at:now + delay})
    armed++
    return timer
  })
  t.mock.method(globalThis, 'clearTimeout', timer => alarms.delete(timer))
  function fire(at) {
    assert.equal(alarms.size, 1)
    const [[timer, alarm]] = alarms
    assert.equal(timer.detached, true)
    assert.equal(alarm.at, at)
    now = at
    alarms.delete(timer)
    alarm.fn()
  }
  const host = createHostReplies({idleMs:10})
  assert.equal(alarms.size, 0)
  const first = request.run({doc}, () => send(host, 'figure_create', {doc})).doc
  now = 2
  const second = send(host, 'figure_open_data', {data:table}, {}, B).data
  now = 5
  for (let i = 0; i < 20; i++) host.expand({doc:first}, A)
  assert.equal(armed, 1)
  fire(10)
  fire(12)
  assert.throws(() => host.expand({data:second}, B), /FIGURE_REF_EXPIRED/)
  fire(15)
  assert.equal(alarms.size, 0)
  assert.throws(() => host.expand({doc:first}, A), /FIGURE_REF_EXPIRED/)
  const pending = {}
  const earlier = host.prepare('figure_create', pending, A, {doc})
  now = 17
  const fresh = send(host, 'figure_create', {doc}).doc
  now = 21
  host.render(pending, earlier)
  fire(25)
  assert.deepEqual(host.expand({doc:fresh}, A).doc, doc)
  assert.equal(alarms.size, 1)
  host.clear()
  assert.equal(alarms.size, 0)
  const virtual = createHostReplies({idleMs:10, clock:() => 0})
  send(virtual, 'figure_create', {doc})
  assert.equal(alarms.size, 0)
})

test('an idle session releases its share without selecting a replacement document', () => {
  let now=0
  const host = createHostReplies({maxEntries:1,clock:()=>now,idleMs:10})
  const draft = send(host,'figure_create',{doc}).doc
  now=9
  const blocked = send(host,'figure_create',{doc},{},B)
  assert.equal(blocked.reference_unavailable.reason,'session_capacity')
  assert.match(blocked.reference_unavailable.next_action,/另存工程/)
  now=10
  assert.ok(send(host,'figure_create',{doc},{},B).doc)
  assert.throws(()=>host.expand({doc:draft},A),/FIGURE_REF_EXPIRED.*expected_sha256.*未保存/)
})

test('byte pressure evicts a recoverable copy before a different unsaved document', () => {
  // Same proportions as 14.5 + 3×11.75 + 14.5 MiB against the 64 MiB cap.
  for (const sizes of [[14.5, 11.75, 11.75, 11.75, 14.5], [10, 40, 15]]) {
    const host = createHostReplies({maxBytes:64 * 1024, clock:()=>0})
    const replies = sizes.map((size, i) => {
      const value = {...doc, id:'doc-'+i, note:''}
      value.note = 'x'.repeat(size * 1024 - Buffer.byteLength(JSON.stringify(value)))
      return i === 0 || i === sizes.length - 1
        ? send(host, 'figure_create', {doc:value})
        : send(host, 'figure_load_project', {ok:true, doc:value, project_sha256:'a'.repeat(64)})
    })
    // In the second case the post-eviction usage is only 25 KiB.
    assert.match(replies.at(-1).cache_warning, /figure_save_project/)
    for (const [i, reply] of replies.entries()) {
      const read = () => host.expand({doc:reply.doc}, A).doc.id
      if (i === 1) assert.throws(read, /FIGURE_REF_EXPIRED/)
      else assert.equal(read(), 'doc-'+i)
    }
  }
})

test('count pressure protects the latest draft of each document, independently of LRU reads', () => {
  const host = createHostReplies({maxEntries:3, clock:()=>0})
  const create = id => send(host, 'figure_create', {doc:{...doc, id}}).doc
  const old = create('x')
  const latest = send(host, 'figure_apply_edits', {doc:{...doc,id:'x',title:'new'}}, {doc:old}).doc
  const other = create('y')
  host.expand({doc:old}, A)
  const third = create('z')
  assert.throws(()=>host.expand({doc:old}, A), /FIGURE_REF_EXPIRED/)
  assert.equal(host.expand({doc:latest}, A).doc.title, 'new')
  assert.equal(host.expand({doc:other}, A).doc.id, 'y')
  assert.equal(host.expand({doc:third}, A).doc.id, 'z')
  const refreshed = send(host, 'figure_apply_edits', {doc:{...doc,id:'y',title:'updated'}}, {doc:other})
  assert.equal(host.expand({doc:refreshed.doc}, A).doc.title, 'updated')
  assert.equal(host.expand({doc:latest}, A).doc.title, 'new')
  assert.equal(host.expand({doc:third}, A).doc.id, 'z')
})

test('a cache full of unrelated drafts warns and leaves the complete result available to save', () => {
  const host = createHostReplies({maxEntries:2, clock:()=>0})
  const first = send(host, 'figure_create', {doc}).doc
  const second = send(host, 'figure_create', {doc:{...doc,id:'doc2'}})
  assert.match(second.cache_warning, /figure_save_project/)
  const args = Object.freeze({})
  const input = {ok:true,doc:{...doc,id:'doc3',note:'private draft content'}}
  const canonical = host.prepare('figure_create', args, A, structuredClone(input))
  const reply = JSON.parse(host.render(args, canonical)[0].text)
  assert.deepEqual(canonical, input)
  assert.equal(reply.reference_unavailable.reason, 'session_capacity')
  assert.match(reply.reference_unavailable.next_action, /另存工程/)
  assert.match(reply.cache_warning, /figure_save_project/)
  assert.ok(!JSON.stringify(reply).includes(input.doc.note))
  assert.deepEqual(host.expand({doc:first}, A).doc, doc)
  assert.equal(host.expand({doc:second.doc}, A).doc.id, 'doc2')
  const other = send(host, 'figure_create', {doc}, {}, B)
  assert.equal(other.reference_unavailable.reason, 'session_capacity')
  assert.throws(()=>host.expand({doc:first}, B), /FIGURE_REF_EXPIRED/)
  send(host, 'figure_save_project', {ok:true,project_sha256:'b'.repeat(64)}, {doc:first})
  const next = send(host, 'figure_load_project', {...input,project_sha256:'c'.repeat(64)})
  assert.deepEqual(host.expand({doc:next.doc}, A).doc, input.doc)
  assert.equal(host.expand({doc:second.doc}, A).doc.id, 'doc2')
})

test('recovery metadata follows only the saved reference, never a sibling, other owner or newer edit', () => {
  const host = createHostReplies({maxEntries:5})
  const hash = 'a'.repeat(64), savedHash = 'b'.repeat(64)
  const loaded = send(host,'figure_load_project',{ok:true,doc,project_sha256:hash})
  assert.equal(loaded.doc_state,'saved')
  const edit = ref=>send(host,'figure_apply_edits',{ok:true,doc},{doc:ref})
  const first=edit(loaded.doc), sibling=edit(loaded.doc)
  const receipt={ok:true,project_sha256:savedHash,path:'synthetic.figureproj.json'}
  assert.deepEqual(send(host,'figure_save_project',receipt,{doc:first.doc}),receipt)
  const branch = edit(sibling.doc)
  assert.equal(branch.base_project_sha256,hash)
  const newer = edit(first.doc)
  assert.equal(newer.doc_state,'unsaved')
  assert.equal(newer.base_project_sha256,savedHash)
  const other = send(host,'figure_create',{ok:true,doc},{},B)
  assert.ok(!('base_project_sha256' in other))
  assert.throws(()=>host.expand({doc:newer.doc},B),error=>!error.message.includes(savedHash))
  host.clear()
  assert.throws(()=>host.expand({doc:newer.doc},A),/figure_load_project.*expected_sha256.*未保存/)
})

test('saved branches guard their own original file even with delayed rendering', () => {
  const host = createHostReplies()
  const path = 'fig.figureproj.json'
  const h0 = 'a'.repeat(64), h1 = 'b'.repeat(64)
  const base = send(host, 'figure_load_project', {ok:true,doc,project_sha256:h0}, {path})
  const edit = Object.freeze({doc:base.doc,ops:[{op:'set_doc_title',title:'B'}]})
  const pending = host.prepare('figure_apply_edits',edit,A,{ok:true,doc:{...doc,title:'B'},applied:1})
  send(host,'figure_save_project',{ok:true,path,project_sha256:h1},{doc:base.doc,path})
  const branch = JSON.parse(host.render(edit,structuredClone(pending))[0].text)
  const save = (ref,params={})=>host.expand({doc:ref,path,...params},A,'figure_save_project')
  assert.equal(save(branch.doc,{path:'./'+path}).expected_sha256,h0)
  assert.equal(save(base.doc).expected_sha256,h1)
  assert.equal(save(branch.doc,{expected_sha256:h1}).expected_sha256,h1)
  assert.ok(!('expected_sha256' in save(branch.doc,{path:'other.figureproj.json'})))
  assert.ok(!('expected_sha256' in save(doc)))
  assert.throws(()=>host.expand({doc:branch.doc,path},B,'figure_save_project'),/FIGURE_REF_EXPIRED/)
  send(host,'figure_save_project',{ok:false,error_code:'PROJECT_CHANGED'},{doc:branch.doc,path})
  assert.equal(save(branch.doc).expected_sha256,h0)
})

test('in-flight edits survive source eviction and saving a copy preserves the first base', () => {
  const host = createHostReplies({maxEntries:1})
  const path = 'original.figureproj.json', copy = 'copy.figureproj.json'
  const h0 = '1'.repeat(64), h1 = '2'.repeat(64)
  const base = send(host, 'figure_load_project', {ok:true,doc,project_sha256:h0}, {path})
  const edit = Object.freeze({doc:base.doc,ops:[{op:'set_doc_title',title:'B'}]})
  host.expand(edit,A,'figure_apply_edits')
  send(host,'figure_load_project',{ok:true,doc:{...doc,id:'other'},project_sha256:h1},{path:copy})
  assert.throws(()=>host.expand({doc:base.doc},A),/FIGURE_REF_EXPIRED/)
  const result = host.prepare('figure_apply_edits',edit,A,{ok:true,doc:{...doc,title:'B'},applied:1})
  const branch = JSON.parse(host.render(edit,structuredClone(result))[0].text)
  const save = target => host.expand({doc:branch.doc,path:target},A,'figure_save_project')
  assert.equal(save(path).expected_sha256,h0)
  assert.equal(save(copy).create_only,true)
  send(host,'figure_save_project',{ok:true,path:copy,project_sha256:h1},{doc:branch.doc,path:copy})
  assert.equal(save(copy).expected_sha256,h1)
  assert.equal(save(path).expected_sha256,h0)
  assert.equal(save('third.figureproj.json').create_only,true)
})

test('full and unattributed requests retain canonical content, control fields stay local', () => {
  const host = createHostReplies()
  assert.deepEqual(send(host,'figure_create',{doc},{reply_mode:'full'}), {doc})
  assert.deepEqual(send(host,'figure_create',{doc},{},{}), {doc})
  assert.deepEqual(host.expand({doc, reply_mode:'compact', detail_id:'id'}, A), {doc})
  assert.throws(() => host.expand({reply_mode:'silent'}, A), /reply_mode/)
})

test('table is transferable without copying rows through chat or losing units', () => {
  const host = createHostReplies()
  const raw = {...table, source_info:{unit:'mA'}}
  const instrument = send(host, 'figure_open_instrument', {table:raw, dataset:{unit:'mA'}})
  const sheet = send(host, 'figure_open_data', {data:table, source_info:raw.source_info})
  assert.equal(instrument.row_count, 2)
  assert.equal(instrument.dataset.unit, 'mA')
  for (const ref of [instrument.table, sheet.data]) {
    assert.ok(ref.figure_ref && !ref.rows)
    const args = {data:{inline:ref}}
    assert.deepEqual(host.expand(args,A).data.inline, raw)
    assert.deepEqual(host.expand({data:ref, table:ref, patterns:[{table:ref}]},A),
      {data:raw, table:raw, patterns:[{table:raw}]})
    for (const op of ['apply_template', 'set_chart_data']) {
      const request = {ops:[{op,data:ref,approved:false}]}
      assert.deepEqual(host.expand(request,A), {ops:[{op,data:raw,approved:false}]})
      assert.throws(() => host.expand(request,B), /FIGURE_REF_EXPIRED/)
      assert.equal(request.ops[0].data, ref)
    }
    assert.throws(() => host.expand(args,B), /FIGURE_REF_EXPIRED/)
    assert.throws(() => host.expand({doc:ref},A), /FIGURE_REF_EXPIRED/)
    assert.deepEqual(args.data.inline, ref)
  }
})

test('history, lineage and export keep actionable evidence while omitting bulk rows', () => {
  const host = createHostReplies()
  const history = Array.from({length:25}, (_,rev)=>({rev,checkpoint:table}))
  const loaded = send(host,'figure_load_project',{doc,history})
  assert.equal(loaded.history_count, 25)
  assert.deepEqual(loaded.history[0], {rev:5})
  const payload = {ok:true, status:'partial', history, charts:[{element_id:'e1',row_count:4400,
    issues:['missing'],rows,points:rows}], lookup:{source_row:1}, limitations:['manual']}
  const audit = send(host,'figure_lineage',payload)
  assert.deepEqual(audit.charts,[{element_id:'e1',row_count:4400,issues:['missing']}])
  assert.deepEqual(audit.lookup,payload.lookup)
  assert.deepEqual(audit.limitations,payload.limitations)
  assert.deepEqual(send(host,'figure_lineage',payload,{reply_mode:'full'}),payload)
  const bundle = send(host,'figure_export_bundle',{result_path:'result.json',changes:history,warnings:['partial']})
  assert.equal(bundle.changes_count,25)
  assert.deepEqual(bundle.warnings,['partial'])
  assert.deepEqual(send(host,'figure_export_bundle',{changes:history}),{changes:history})
})

test('compact bundles drop only identical aliases and preserve native fields and layout problems', () => {
  const host = createHostReplies()
  const payload = {
    result_path:'result.json', changes:[], status:'partial',
    source:[{path:'a.csv'}], sources:[{path:'a.csv'}],
    uncertainty:['请核对图框'], audit_uncertainty:['请核对图框'],
    checks:[{name:'export_bounds',issues:[{code:'CHART_OUTSIDE_PAGE',row_indices:[0,1]}]}]
  }
  const compact = send(host,'figure_export_bundle',payload)
  assert.equal(compact.source,undefined)
  assert.equal(compact.audit_uncertainty,undefined)
  for (const key of ['status','sources','uncertainty','checks']) assert.deepEqual(compact[key],payload[key])
  assert.deepEqual(send(host,'figure_export_bundle',payload,{reply_mode:'full'}),payload)
  for (const uncertainty of ['未标定', ['需复核'], {note:'人工'}]) {
    const mixed = {...payload,uncertainty,source:[{path:'b.csv'}]}
    const short = send(host,'figure_export_bundle',mixed)
    for (const key of ['source','sources','uncertainty','audit_uncertainty']) assert.deepEqual(short[key],mixed[key])
  }
})

test('a compact history cursor preserves earlier pages and never expands the raw operations', () => {
  const host = createHostReplies()
  const ref = send(host, 'figure_create', {doc}).doc
  const args = {doc:ref, before_rev:20}
  assert.deepEqual(host.expand(args, A, 'figure_history'), {doc,before_rev:20,reply_mode:'compact'})
  assert.deepEqual(host.expand({...args,reply_mode:'full'}, A, 'figure_history'), {doc,before_rev:20})
  const page = {reply_mode:'compact',history:[{rev:19,operation_types:['move'],checkpoint:true}],
    origin_rev:4,history_count:35,next_before_rev:19}
  const reply = send(host,'figure_history',page,args)
  for (const key of Object.keys(page)) assert.deepEqual(reply[key],page[key])
  const raw = {history:[{rev:5,ops:[{op:'add_element',element:doc},{op:'add_element'}]}]}
  const loaded = send(host,'figure_load_project',raw)
  assert.deepEqual(loaded.history,[{rev:5,operation_types:['add_element']}])
  assert.equal(loaded.next_before_rev,null)
})

test('only session references opt into compact lineage automatically', () => {
  const host = createHostReplies()
  const ref = send(host,'figure_create',{doc}).doc
  const audit = params => host.expand(params, A, 'figure_lineage')
  assert.deepEqual(audit({doc:ref}), {doc,reply_mode:'compact'})
  assert.deepEqual(audit({doc:ref,reply_mode:'full'}), {doc})
  assert.deepEqual(audit({doc}), {doc})
  assert.deepEqual(audit({doc,reply_mode:'compact'}), {doc,reply_mode:'compact'})
  assert.deepEqual(host.expand({doc:ref}, A, 'figure_check'), {doc})
  assert.throws(() => host.expand({doc:ref}, B, 'figure_lineage'), /FIGURE_REF_EXPIRED/)
  const lookup = {matches:[{source_rows:[0,1],source_row_count:192}],count:192,
    omitted_matches:191,point_count:1}
  const charts = [{element_id:'e1',mapped_row_count:192,excluded_row_count:1,issues:[]}]
  const reply = send(host,'figure_lineage',{charts,lookup,history_count:7},{doc:ref})
  assert.equal(reply.history_count,7)
  assert.deepEqual(reply.lookup,lookup)
  assert.deepEqual(reply.charts,charts)
})

test('whole-chart lookup and aggregated points cannot reintroduce all rows into chat', () => {
  const host = createHostReplies()
  const many = Array.from({length:100}, (_,i) => i)
  const point = {raw_points:many}
  const matched = {raw_point:{y:20}, source_row:0, source_rows:many, point, value:25}
  for (const matches of [[matched], Array(100).fill(matched)]) {
    const lookup = {count:matches.length, matches, points:[point]}
    const payload = {charts:[], lookup}
    const reply = send(host,'figure_lineage',payload).lookup
    assert.equal(reply.matches[0].raw_point.y,20)
    assert.equal(reply.matches[0].value,25)
    assert.equal(reply.matches[0].source_row_count,100)
    assert.equal(reply.matches.length+reply.omitted_matches,matches.length)
    assert.ok(!JSON.stringify(reply).includes('raw_points'))
    assert.deepEqual(send(host,'figure_lineage',payload,{reply_mode:'full'}), payload)
  }
})

test('catalog details remain accessible, including identifiers and unsupported capabilities', () => {
  const host = createHostReplies()
  for (const key of ['templates', 'journals']) {
    const list = Array.from({length:4}, (_,i)=>({id:'id'+i,notes:'extra',can_apply:false,dpi_min:300}))
    const payload = {[key]:list}
    const tool = 'figure_'+key
    const reply = send(host,tool,payload)
    assert.equal(reply[key][0].notes,undefined)
    assert.equal(reply[key][0].id,'id0')
    assert.equal(key==='templates' ? reply[key][0].can_apply : reply[key][0].dpi_min,
      key==='templates' ? false : 300)
    assert.deepEqual(send(host,tool,payload,{detail_id:'id1'})[key],[list[1]])
    assert.throws(()=>send(host,tool,payload,{detail_id:'invalid'}),/detail_id/)
    assert.deepEqual(send(host,tool,payload,{reply_mode:'full'}),payload)
  }
})

test('pair refresh keeps scientific checks in chat and the complete replay in the host', () => {
  const host = createHostReplies()
  const name = 'figure_data_pair'
  assert.ok(hasReplyMode({name}))
  const replay = {recipe:'kinetics_dsf', labels:{y_label:'Rate (a.u.)'},
    style:{origin:{}, current:{items:{'plot-b':{stroke:'#862E87'}}}}, outputs:{svg:'fingerprint'}}
  const report = {ok:true, status:'ready_for_review', output_directory:'out',
    metrics:{delta_tm:-6.5,reference_group:'WT',target_group:'K142A',n:{WT:3,K142A:3}},
    changes:{preserved:['右图样式']}, checks:{data:{bars:18,points:220,status:'pass'}},
    warnings:['请确认是原始荧光。'], human_review:'not_performed'}
  const payload = {...report, replay}
  const args = Object.freeze({refresh_project:'saved.figureproj.json'})
  assert.equal(host.prepare(name,args,A,payload),payload)
  const {detail_hint, ...visible} = JSON.parse(host.render(args,structuredClone(payload))[0].text)
  assert.match(detail_hint,/pair\.json/)
  assert.deepEqual(visible,{...report,recipe:replay.recipe,labels:replay.labels})
  assert.deepEqual(host.expand({...args,reply_mode:'full'},A,name),args)
  assert.deepEqual(send(host,name,payload,{reply_mode:'full'}),payload)
  assert.deepEqual(send(host,name,payload,{},{}),payload)
  const partial = {...payload,ok:false,status:'partial',error:'replay failed'}
  assert.deepEqual(send(host,name,partial),partial)
})

test('opt-in tool profiles preserve the pair workflow and every default tool', () => {
  const {tools} = JSON.parse(readFileSync(new URL('./tools.json',import.meta.url)))
  assert.equal(selectHostTools(tools),tools)
  assert.equal(selectHostTools(tools,'all'),tools)
  const names = profile => selectHostTools(tools,profile).map(t => t.name)
  const charts = names('charts'), pairs = names('pairs')
  assert.ok(pairs.every(name => charts.includes(name)))
  for (const name of ['figure_data_pair','figure_lineage','figure_check','figure_apply_edits',
    'figure_save_project','figure_load_project','figure_export_bundle','figure_scientific_audit']) {
    assert.ok(pairs.includes(name),name)
  }
  assert.ok(charts.includes('figure_create_chart') && !pairs.includes('figure_create_chart'))
  assert.ok(!charts.includes('figure_fit_peaks') && !charts.includes('figure_schematic'))
  assert.throws(() => selectHostTools(tools,'chart'),/toolProfile/)
})

test('compact metadata preserves whole lines, acquisition settings and frozen table provenance', () => {
  const host = createHostReplies()
  const headers = ['# 超长'.repeat(600), ...Array(100).fill('备注'.repeat(30)),
    '# Laser: 532 nm', '# Exposure: 0.25 s']
  const row_gaps = Array.from({length:30}, (_,i) => [i,2*i+3])
  const source_info = {headers,row_gaps,header_row:1,sheet_name:'test'}
  const value = {data:table,source_info}
  const preview = send(host,'figure_open_data',value)
  const meta = preview.source_info
  assert.ok(Buffer.byteLength(JSON.stringify(meta.headers)) <= 1024)
  assert.ok(meta.headers.length <= 8)
  assert.deepEqual(meta.headers.slice(-2),headers.slice(-2))
  assert.equal(meta.headers_omitted+meta.headers.length,headers.length)
  assert.equal(meta.row_gap_count,30)
  assert.ok(!Object.hasOwn(meta,'row_gaps'))
  const inline = host.expand({data:{inline:preview.data}},A).data.inline
  assert.deepEqual(inline.source_info,source_info)
  assert.deepEqual(send(host,'figure_create_chart',{doc,source_info}).source_info,meta)
  assert.deepEqual(send(host,'figure_open_data',value,{reply_mode:'full'}),value)
  assert.deepEqual(send(host,'figure_open_data',{source_info:{headers:['# x: 2 mM']}}),
    {source_info:{headers:['# x: 2 mM']}})
})

test('long pair evidence cannot reinsert omitted headers or hide scientific warnings', () => {
  const host = createHostReplies()
  const header = '# Intensity ' + 'α'.repeat(5000)
  const payload = {ok:true,status:'ready_for_review',output_directory:'out',replay:{recipe:'her_raman'},
    warnings:['核对'], checks:{a:'pass'}, metrics:{headers:[header],ratio:0.83},
    semantics:{status:'needs_review',evidence:[{role:'拉曼信号',detected:'强度',header}]}}
  const visible = send(host,'figure_data_pair',payload)
  assert.equal(visible.metrics.headers_omitted,1)
  assert.equal(visible.metrics.ratio,0.83)
  assert.deepEqual(visible.semantics.evidence,[{role:'拉曼信号',detected:'强度',header_omitted_bytes:Buffer.byteLength(header)}])
  assert.deepEqual(visible.warnings,payload.warnings)
  assert.deepEqual(visible.checks,payload.checks)
  assert.deepEqual(send(host,'figure_data_pair',payload,{reply_mode:'full'}),payload)
})

test('pair failures bound duplicated header text without dropping decisions or inventing line numbers', () => {
  const name = 'figure_data_pair'
  const code = 'PAIR_SIGNAL_CONFLICT'
  const header = 'Laser: 633 nm  ' + '备注😀'.repeat(5000) + '  Normalization: on'
  const expected = '须提供未归一化、未扣基线且未求导的原始拉曼强度'
  const conflicts = [{field:'right_path',header,expected,error_code:code},
    {field:'right_path',header:'Wavelength (nm)',expected:'拉曼位移要求 cm⁻¹',error_code:'PAIR_UNIT_CONFLICT'}]
  const payload = {ok:false,status:'needs_input',error_code:code,field:'right_path',header,expected,
    error:'请核对 right_path 的「' + header + '」。' + expected + '。未自动换算或改变数据。',
    conflicts, next_action:'review_signal',retry_unchanged:false,warnings:['请核实实验记录。']}
  const original = structuredClone(payload)
  const text = toolFailure(name,payload,{input:{},exec:A}).message
  assert.ok(Buffer.byteLength(text)<1500)
  assert.ok(text.includes(expected) && text.includes('未自动换算或改变数据'))
  assert.ok(!text.includes('备注'))
  const details = JSON.parse(text.split('\n')[1])
  assert.deepEqual(details.conflicts[0],{field:'right_path',expected,error_code:code,
    header_omitted_bytes:Buffer.byteLength(header),header_terms:['Normalization']})
  assert.deepEqual(details.conflicts[1],conflicts[1])
  assert.ok(!Object.hasOwn(details,'line'))
  assert.deepEqual(details.warnings,payload.warnings)
  assert.equal(details.next_action,'review_signal')
  assert.equal(details.retry_unchanged,false)
  const full = toolFailure(name,payload).message
  assert.equal(toolFailure(name,payload,{input:{reply_mode:'full'},exec:A}).message,full)
  assert.equal(toolFailure(name,payload,{input:{},exec:{}}).message,full)
  // A tool without reply_mode still gets its entire diagnostic.
  assert.equal(toolFailure('figure_save_project',payload,{input:{},exec:A}).message,full)
  const unrelated = toolFailure('figure_check',payload,{input:{},exec:A}).message
  assert.doesNotMatch(unrelated,/header_terms|header_hint/)
  assert.ok(Buffer.byteLength(unrelated) <= 12 * 1024)
  assert.equal(full.split(header).length,3)
  assert.deepEqual(payload,original)
})

test('pair error header budget is shared, retaining short errors and reported locations', () => {
  const name = 'figure_data_pair'
  const failure = conflicts => ({status:'needs_input',field:'right_path',line:123,column:2,
    error:'核对原始位移。',error_code:'PAIR_UNIT_CONFLICT',conflicts})
  const short = failure([{header:'位移 (nm)',field:'right_path'}])
  const compact = value => toolFailure(name,value,{input:{reply_mode:'compact'},exec:A}).message
  assert.equal(compact(short),toolFailure(name,short).message)
  const many = failure(Array.from({length:20}, (_,i) => ({header:'谱'.repeat(200)+i,field:'right_path'})))
  const info = JSON.parse(compact(many).split('\n')[1])
  assert.equal(info.line,123)
  assert.equal(info.column,2)
  assert.equal(info.conflicts.length,20)
  assert.deepEqual(info.conflicts[0],many.conflicts[0])
  assert.ok(info.conflicts.slice(1).every(c => c.header_omitted_bytes > 600 && !c.header && !c.header_terms))
})

test('structured failure explains recovery without attaching the failed document', () => {
  const error = toolFailure('figure_check', {ok:false,doc, warnings:[{code:'NO_ANCHOR',message:'需要锚点'}],
    next_action:'add_anchor',annotations:{repair_ops:[{op:'set_text'}]},rendered_layout:{status:'issue'}})
  for (const part of ['需要锚点','NO_ANCHOR','add_anchor','repair_ops','rendered_layout']) {
    assert.ok(error.message.includes(part))
  }
  assert.ok(!error.message.includes('checkpoint'))
})

test('compact tool hints preserve enums, error recovery and scientific constraints', () => {
  const {tools} = JSON.parse(readFileSync(new URL('./tools.json',import.meta.url)))
  const strings = {}
  let oldBytes = 0, newBytes = 0
  for (const tool of tools) {
    let hints = hostDescription(tool)
    assert.ok(hints)
    oldBytes += Buffer.byteLength(tool.description)
    for (const [key, prop] of Object.entries(tool.inputSchema.properties)) {
      const desc = hostParameterDescription(tool,key,prop)
      oldBytes += Buffer.byteLength(prop.description || '')
      hints += ' ' + desc
      for (const choice of prop.enum || []) if (choice !== null) assert.ok(hints.includes(String(choice)), tool.name+':'+choice)
    }
    strings[tool.name] = hints
    newBytes += Buffer.byteLength(hints)
  }
  assert.ok(newBytes < oldBytes * .7)
  const ops = strings.figure_apply_edits.match(/支持 ([a-z_,]+)。/)[1].split(',')
  assert.deepEqual(ops.sort(), [...globalThis.FigOps.OP_TYPES].sort())
  const full = tools.find(t => t.name === 'figure_apply_edits').description
  assert.deepEqual(full.match(/合法操作：([a-z_, ]+)。/)[1].split(/, */).sort(), ops)
  for (const name of ['figure_data_pair','figure_export_bundle']) {
    assert.match(strings[name], /delivery_files/)
    assert.match(tools.find(t => t.name === name).description, /delivery_files/)
  }
  assert.match(strings.figure_scientific_audit, /point_errors/)
  assert.match(strings.figure_apply_edits,/set_canvas/)
  assert.match(strings.figure_apply_edits,/update_canvas/)
  assert.match(strings.figure_create_chart,/point_errors|95CI/)
  assert.match(strings.figure_create_chart,/分组折线用 group，散点分组用 color/)
  assert.match(strings.figure_open_data,/UTF-8 双列光谱 TXT/)
  assert.match(strings.figure_open_data,/stats\.n_rows.*TXT 不返回 data.*data\.path/)
  assert.match(strings.figure_render,/format=svg/)
  assert.match(strings.figure_render,/rendered_layout.*reply_mode=full/)
  assert.match(strings.figure_data_pair,/next_action/)
  assert.match(strings.figure_data_pair,/ΔTm/)
  assert.match(strings.figure_check,/repair_ops/)
  assert.match(strings.figure_create_chart,/figure_ref/)
  for (const name of ['figure_open_data','figure_lineage','figure_history','figure_load_project',
    'figure_render','figure_check','figure_export']) {
    assert.ok(hasReplyMode({name}))
  }
  assert.equal(hostDescription({name:'unknown',description:'fallback'}),'fallback')
  assert.equal(hostParameterDescription(null,'doc',{description:'legacy'}),'legacy')
})

test('compact preview retains the layout verdict and omits only whole long SVGs', () => {
  const host = createHostReplies()
  const name = 'figure_render'
  const svg = '<svg><text>' + '中文🧪'.repeat(2400) + '</text></svg>'
  const rendered_layout = {status:'issue',issues:['文字与曲线相交'],overlap_mm:[10,12,14,16],dpi:300}
  const value = {ok:true,status:'needs_layout_review',svg,rendered_layout}
  const args = Object.freeze({doc})
  assert.equal(host.prepare(name,args,A,value),value)
  const detached = structuredClone(value)
  const reply = JSON.parse(host.render(args,detached)[0].text)
  assert.deepEqual(detached,value)
  assert.equal(value.svg,svg)
  assert.equal(reply.status,value.status)
  assert.deepEqual(reply.rendered_layout,rendered_layout)
  assert.equal(reply.svg_omitted_bytes,Buffer.byteLength(svg))
  assert.ok(!Object.hasOwn(reply,'svg'))
  assert.match(reply.detail_hint,/未目检.*reply_mode=full/)
  assert.deepEqual(send(host,name,value,{doc,reply_mode:'full'}),value)
  assert.deepEqual(send(host,name,value,{doc},{}),value)
  assert.deepEqual(host.expand({doc,reply_mode:'compact'},A,name),{doc})
  const small = {...value,svg:'<svg/>'}
  assert.deepEqual(send(host,name,small),small)
})

test('layout refusals retain coordinates, uncertainty, correction hints and safe full diagnostics', () => {
  for (const [status,code] of [['issue','EXPORT_LAYOUT_ISSUE'],['needs_review','EXPORT_LAYOUT_UNVERIFIED']]) {
    const rendered_layout = {status,issues:['核对'.repeat(5000)],overlap_mm:[1,2,3,4],dpi:300}
    for (const name of ['figure_check','figure_export','figure_export_bundle']) {
      const payload = {ok:false,error:'版面待核实',rendered_layout,human_visual_review:'not_performed'}
      if (name !== 'figure_check') Object.assign(payload,{error_code:code,next_action:'review_layout',field:'doc'})
      const original = structuredClone(payload)
      const message = toolFailure(name,payload,{input:{},exec:A}).message
      assert.ok(Buffer.byteLength(message) <= 12 * 1024)
      const detail = JSON.parse(message.split('\n')[1])
      assert.equal(detail.error_code,payload.error_code)
      assert.equal(detail.next_action,'review_layout')
      assert.equal(detail.retry_unchanged,false)
      assert.match(detail.usage,status === 'issue' ? /overlap_mm.*figure_check/ : /检查未完成.*勿判为通过/)
      assert.doesNotMatch(detail.usage,/layout_draft/)
      assert.equal(detail.human_visual_review,'not_performed')
      assert.deepEqual(detail.rendered_layout,{status,issues_omitted:1,overlap_mm:[1,2,3,4],dpi:300})
      const full = toolFailure(name,payload,{input:{reply_mode:'full'},exec:A}).message
      assert.equal(full,toolFailure(name,payload).message)
      assert.deepEqual(JSON.parse(full.split('\n')[1]).rendered_layout,rendered_layout)
      assert.deepEqual(payload,original)
    }
  }
})

test('session hints guide TXT and point error correction without guessing or replacing backend instructions', () => {
  const txt = 'TXT 第 3 行不是双列数值，请用 # 标明采集信息'
  const badError = 'point_errors 需要实际存在的 column 和 SD/SEM/95CI 类型'
  const badWidth = '桥调用失败：调用 render.to_svg 失败：FigRender：元素 chart-a（chartType=line）渲染失败：第 2 行误差须为非负有限数'
  const input = {point_errors:{column:'bad',spread:'SD'}}
  for (const [name,error,action] of [['figure_open_data',txt,'review_source'],
    ['figure_create_chart',badWidth,'review_point_errors'],
    ['figure_create_chart',txt,'review_source'],['figure_create_chart',badError,'review_point_errors']]) {
    const value = {ok:false,error}
    const [message,json] = toolFailure(name,value,{input,exec:A}).message.split('\n')
    const detail = JSON.parse(json)
    assert.equal(message,error)
    assert.equal(detail.next_action,action)
    assert.equal(detail.retry_unchanged,false)
    assert.match(detail.usage,error === txt ? /勿删测点/ : /SD\/SEM\/95CI.*勿猜值/)
    assert.ok(!Object.hasOwn(detail,'line'))
    assert.equal(toolFailure(name,value,{input,exec:{}}).message,error)
    assert.equal(toolFailure(name,value,{input:{...input,reply_mode:'full'},exec:A}).message,error)
    const backend = {...value,field:'data',next_action:'inspect',usage:'核对原表'}
    assert.equal(toolFailure(name,backend,{input,exec:A}).message,toolFailure(name,backend).message)
  }
  assert.equal(toolFailure('figure_create_chart',{error:badError},{input:{},exec:A}).message,badError)
  assert.equal(toolFailure('figure_create_chart',{error:badWidth},{input:{},exec:A}).message,badWidth)
  assert.equal(toolFailure('figure_apply_edits',{error:txt},{input,exec:A}).message,txt)
  const invalid = {ok:false,error:'整批未应用',error_code:'EDIT_INVALID',field:'ops[0]',retry_unchanged:false,
    next_action:'correct_edit_parameters',usage:'set_canvas: {canvas:{width_mm, height_mm, dpi, background, ...}}'}
  assert.equal(toolFailure('figure_apply_edits',invalid,{input:{ops:[{op:'update_canvas'}]},exec:A}).message,
    toolFailure('figure_apply_edits',invalid).message)
})

test('long edit text is omitted whole in compact replies and still retrievable by exact ID', () => {
  const host = createHostReplies()
  const text = '浓度🧪𠀁'.repeat(2000) + ' (μmol/L)'
  const elements = [{id:'heading',type:'text',name:'x'.repeat(1024),text}]
  const payload = {ok:true,doc:{...doc,elements},applied:1,warnings:['请核对浓度单位。']}
  const name = 'figure_apply_edits'
  const reply = send(host,name,payload)
  assert.deepEqual(reply.overview.elements,[{id:'heading',type:'text',name:elements[0].name,
    text_omitted_bytes:Buffer.byteLength(text)}])
  assert.match(reply.doc_hint,/figure_anchors.*element_query.*id/)
  assert.deepEqual(reply.warnings,payload.warnings)
  const restored = host.expand({doc:reply.doc},A).doc
  assert.deepEqual(queryElements(restored,{id:'heading'}).elements,elements)
  assert.deepEqual(send(host,name,payload,{reply_mode:'full'}),payload)
  assert.deepEqual(send(host,name,payload,{},{}),payload)
})

test('compact UTF-8 budget covers escaped text, aggregate labels, references and recovery', () => {
  const host = createHostReplies({maxEntries:1})
  const elements = Array.from({length:60},(_,i)=>({id:'e'+i,type:'text',text:'🧪\n"'.repeat(100)}))
  const warning = {code:'VERIFY_UNIT',message:'请核对 mM/s。'}
  const oversized = {code:'MISSING_LABEL',message:'过长'.repeat(8000)}
  const input = {ok:true,doc:{...doc,elements},warnings:[oversized,warning],project_sha256:'f'.repeat(64)}
  const args = Object.freeze({})
  const canonical = host.prepare('figure_load_project',args,A,input)
  const render = () => {
    const raw = host.render(args,Object.freeze(structuredClone(canonical)))[0].text
    assert.ok(Buffer.byteLength(raw)<=12288)
    assert.ok(!raw.includes('过长'))
    return JSON.parse(raw)
  }
  const reply = render()
  assert.ok(reply.compact_omitted)
  assert.equal(reply.project_sha256,input.project_sha256)
  assert.equal(reply.doc_state,'saved')
  assert.match(reply.cache_warning,/figure_save_project/)
  assert.deepEqual(reply.overview.elements,elements.map(({id,type})=>({id,type})))
  assert.deepEqual(reply.warnings,[warning])
  assert.deepEqual(reply.warnings_omitted_codes,[oversized.code])
  assert.equal(reply.warnings_omitted,1)
  assert.deepEqual(host.expand({doc:reply.doc},A).doc,input.doc)
  assert.deepEqual(render(),reply)
  host.clear()
  const expired = render()
  assert.ok(!expired.doc)
  assert.equal(expired.reference_unavailable.reason,'expired')
  assert.match(expired.reference_unavailable.next_action,/figure_load_project/)
  assert.deepEqual(canonical,input)
})

test('oversized failure preserves whole recovery fields without truncated operations', () => {
  const msg = '检查"输入"🧪\n'.repeat(3000)
  const name = 'figure_data_pair'
  const error = {ok:false,status:'needs_input',error:msg,field:'left_path',error_code:'PAIR_UNIT_CONFLICT',
    retry_unchanged:false,next_action:'review_units',warnings:['核对表头。'],
    repair_ops:[{op:'set_text',text:msg}],conflicts:[{field:'left_path',expected:'mM/s'}]}
  const raw = toolFailure(name,error,{input:{},exec:A}).message
  assert.ok(Buffer.byteLength(raw)<=12288)
  assert.ok(!raw.includes('🧪'))
  const details = JSON.parse(raw.split('\n')[1])
  for (const key of ['status','error_code','field','retry_unchanged','next_action','warnings','conflicts']) {
    assert.deepEqual(details[key],error[key])
  }
  assert.equal(details.error_omitted_bytes,Buffer.byteLength(msg))
  assert.equal(details.repair_ops,undefined)
  assert.match(details.compact_hint,/勿盲目重试/)
  const full = toolFailure(name,error,{input:{reply_mode:'full'},exec:A}).message
  assert.ok(full.includes(msg))
  assert.equal(toolFailure(name,error,{input:{},exec:{}}).message,full)
})

test('oversized host replies preserve verified files and failed scientific verdicts', () => {
  const host = createHostReplies()
  const delivery_files = ['figure.svg', 'figure.png', 'figure.pdf', 'pair.json']
  const got = send(host,'figure_data_pair',{ok:true,status:'ready_for_review',delivery_files,
    output_directory:'D:/local/out', replay:{recipe:'her_raman'}, metrics:{long:'x'.repeat(14000)}})
  assert.deepEqual(got.delivery_files, delivery_files)
  assert.equal(got.output_directory,'D:/local/out')
  const error = toolFailure('figure_scientific_audit', {ok:false,scientific_ready:false,
    rendered_layout:{status:'issue'}, annotations:{status:'needs_review',issues:['x'.repeat(14000)]},
    error:'collision'}, {input:{reply_mode:'compact'},exec:{agent:{session:{id:'audit'}}}})
  const diagnostic = JSON.parse(error.message.split('\n')[1])
  assert.equal(diagnostic.scientific_ready,false)
  assert.equal(diagnostic.next_action,'review_layout')
  assert.equal(diagnostic.rendered_layout.status,'issue')
  assert.equal(diagnostic.annotations.status,'needs_review')
  assert.ok(Buffer.byteLength(error.message)<=12288)
})

test('large compact bundles retain the complete output location and all small checks', () => {
  const host = createHostReplies()
  const input = {ok:true,status:'partial',result_path:'D:/local/实验/result.json',changes:[],
    checks:[{name:'source',status:'issue'}],errors:[{code:'SOURCE_MISSING'}],
    artifacts:[{path:'x'.repeat(14000)}]}
  const got = send(host,'figure_export_bundle',input)
  assert.ok(Buffer.byteLength(JSON.stringify(got))<=12288)
  assert.ok(got.compact_omitted)
  assert.equal(got.artifacts,undefined)
  for (const key of ['result_path','status','errors','checks']) assert.deepEqual(got[key],input[key])
  assert.deepEqual(send(host,'figure_export_bundle',input,{reply_mode:'full'}),input)
})
