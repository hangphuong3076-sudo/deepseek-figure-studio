import assert from 'node:assert/strict'
import {webcrypto} from 'node:crypto'
import {readFileSync} from 'node:fs'
import {test} from 'node:test'
import vm from 'node:vm'

const scripts = ['lib/figdoc', 'lib/ops', 'viewer_static/app/state',
  'viewer_static/app/viewer-boot', 'viewer_static/app/tabs', 'viewer_static/app/store'].map(path =>
  new vm.Script(readFileSync(new URL('./' + path + '.js', import.meta.url), 'utf8'), {filename:path}))
const build = {build_id:'a'.repeat(20), build_protocol:1}
const turn = () => new Promise(resolve => setImmediate(resolve))
function deferred() {
  let resolve
  const promise = new Promise(r => {resolve = r})
  return {promise, resolve}
}

async function setup() {
  const writes = [], errors = []
  const env = vm.createContext({
    TextEncoder, Blob, structuredClone, crypto:webcrypto, URLSearchParams,
    setTimeout:()=>1, clearTimeout(){}, setInterval:()=>1,
    location:{protocol:'http:', search:''},
    document:{
      querySelector:()=>({getAttribute:key => key === 'content' ? build.build_id : '1'}),
      getElementById:()=>null, createElement:()=>({style:{},setAttribute(){}}),
      body:{appendChild(){}}
    }
  })
  scripts.forEach(script => script.runInContext(env))
  const {App, Tabs, ViewerBoot:boot} = env
  const doc = id => ({...env.FigDoc.create(), id, title:id})
  const response = (id, token) => ({ok:true, exists:true, doc:doc(id), active_id:id,
    tabs:[{id:'A'}, {id:'B'}], save_token:token})
  const reply = (data, status=200) => ({status, ok:status===200, json:async()=>data})
  const fixture = {App, Tabs, boot, env, writes, errors, doc, response, reply,
    edit:title => App.commit([{op:'set_doc_title', title}]),
    post:async () => reply(response('B', 'token-b'))}
  env.fetch = async (url, opts={}) => {
    if (!opts.body) {
      if (url === '/api/health') return reply(build)
      if (url === '/api/tabs/closed') return reply({ok:true, closed:[]})
      return reply(response('A','token-a'))
    }
    const body = JSON.parse(opts.body)
    writes.push({url, body})
    return fixture.post(url, body)
  }
  App.setDoc(await boot.loadInitialDoc(), {reason:'boot'})
  App.on('error', e => errors.push(e.text))
  boot.attachAutoSave()
  await turn()
  await Tabs.refresh()
  return fixture
}

test('edits and undo during a switch are refused on the original canvas', async () => {
  const f = await setup()
  const arrived = deferred(), release = deferred()
  f.post = async () => {
    arrived.resolve()
    await release.promise
    return f.reply(f.response('B', 'token-b'))
  }
  const sw = f.Tabs.switchTab('B')
  await arrived.promise
  const rejected = await f.edit('wrong tab')
  assert.equal(rejected.applied, 0)
  assert.equal(rejected.stale, true)
  assert.match(f.errors[0], /修改未应用/)
  await assert.rejects(f.App.publishDoc(() => f.doc('A'), {reason:'undo'}), /切换画布/)
  assert.equal(f.App.doc.title, 'A')
  release.resolve()
  assert.ok(await sw)
  assert.equal(f.App.doc.id, 'B')
  assert.equal(f.Tabs.state.activeId, 'B')
  assert.equal((await f.boot.saveNow()).ok, true)
  assert.equal(f.writes.length, 1)
  assert.equal((await f.edit('B revised')).applied, 1)
  assert.ok((await f.boot.saveNow()).ok)
  assert.equal(f.writes[1].body.base_token, 'token-b')
  assert.equal(f.writes[1].body.doc.id, 'B')
})

test('the tab request waits for an earlier edit and its saved token', async () => {
  const f = await setup()
  const hashing = deferred(), finish = deferred(), saving = deferred(), saved = deferred()
  const kernel = f.env.FigOps
  f.env.FigOps = {...kernel, async finalizeHistory(...args) {
    hashing.resolve()
    await finish.promise
    return kernel.finalizeHistory(...args)
  }}
  f.post = async url => {
    if (url === '/api/current') {
      saving.resolve()
      await saved.promise
      return f.reply({ok:true, save_token:'token-a2'})
    }
    return f.reply(f.response('B', 'token-b'))
  }
  const edit = f.edit('A revised')
  await hashing.promise
  const sw = f.Tabs.switchTab('B')
  await turn()
  assert.equal(f.writes.length, 0)
  finish.resolve()
  await saving.promise
  assert.equal(f.writes.length, 1)
  assert.equal(f.writes[0].body.base_token, 'token-a')
  assert.equal(f.writes[0].body.doc.title, 'A revised')
  saved.resolve()
  assert.equal((await edit).applied, 1)
  assert.ok(await sw)
  assert.equal(f.writes[1].body.base_token, 'token-a2')
  assert.equal(f.App.doc.id, 'B')
  assert.equal(f.boot.baseToken(), 'token-b')
})

test('a failed flush retains the draft, releases the queue and allows explicit retry', async () => {
  const f = await setup()
  f.post = async () => f.reply({ok:false}, 500)
  await f.edit('A unsaved')
  assert.equal(await f.Tabs.switchTab('B'), null)
  assert.equal(f.App.doc.title, 'A unsaved')
  assert.equal(f.writes.length, 1)
  f.post = async () => f.reply({ok:true, save_token:'token-a2'})
  assert.equal((await f.boot.saveNow()).ok, true)
  assert.equal(f.writes[1].body.doc.title, 'A unsaved')
  assert.equal((await f.edit('A revised')).applied, 1)
})

test('opening a project cannot replace a draft after a failed tab write', async () => {
  const f = await setup()
  const loaded = []
  f.env.FigStore = {
    use(){}, adapters:{localStorage:()=>({open:async()=>{}})},
    loadProject:async id => {loaded.push(id); return f.doc(id)},
    docFromProject:doc => doc
  }
  const store = f.env.Store
  await store.attach()
  await f.edit('A unsaved')
  f.post = async () => f.reply({ok:false}, 500)
  assert.equal(await store.open('A'), f.App.doc)
  assert.equal(await store.open('B'), null)
  assert.equal(await store.open('C'), null)
  assert.deepEqual(loaded, ['C'])
  assert.equal(f.App.doc.title, 'A unsaved')
  assert.ok(f.writes.every(w => w.url === '/api/current' && w.body.doc.id === 'A'))
})

for (const [op, run] of [
  ['new', f=>f.Tabs.newTab(f.doc('C'))],
  ['switch', f=>f.Tabs.switchTab('B')],
  ['close', f=>f.Tabs.closeTab('A')],
  ['restore', f=>f.Tabs.restoreTab('C.figureproj.json')]
]) {
  test(op+' sends page build and rejects a replaced service before next health poll', async () => {
    const f = await setup()
    f.post = async () => f.reply({ok:false, error_code:'BUILD_MISMATCH',
      ...build, build_id:'b'.repeat(20)}, 412)
    assert.equal(await run(f), null)
    assert.equal(f.writes[0].url, '/api/tabs/'+op)
    assert.deepEqual(f.writes[0].body.expected_build, build)
    assert.equal(f.boot.baseToken(), 'token-a')
    assert.equal(f.App.doc.id, 'A')
    await f.edit('local change')
    const result = await f.boot.saveNow()
    assert.equal(result.dirty, true)
    assert.equal(result.extra, 'build-mismatch')
    assert.equal(f.writes.length, 1)
  })
}
