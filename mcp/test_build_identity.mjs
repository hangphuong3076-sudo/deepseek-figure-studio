import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {webcrypto} from 'node:crypto'
import vm from 'node:vm'

const source = readFileSync(new URL('./viewer_static/app/viewer-boot.js', import.meta.url), 'utf8')
const identity = {build_id:'a'.repeat(20), build_protocol:1, version:'1.10.0'}
const other = 'b'.repeat(20)

function launch(page, query, service) {
  let changed, banner
  const writes = [], beacons = []
  const ctx = vm.createContext({
    URLSearchParams, TextEncoder, Blob, console, crypto:webcrypto,
    location:{protocol:'http:', search:query},
    setTimeout:()=>1, clearTimeout(){}, setInterval:()=>1,
    navigator:{sendBeacon:(...v)=>beacons.push(v)},
    document:{
      querySelector:()=>page && {getAttribute:key => key==='content' ? page.build_id : String(page.build_protocol)},
      createElement:()=>({style:{},setAttribute(){}}),
      body:{appendChild:e=>{banner=e}},
    },
    App:{commit(){},on:(key,callback)=>{if (key==='doc:changed') changed=callback}},
    fetch:async (url,opts)=>{
      if (url==='/api/health') return {ok:true,json:async()=>service}
      assert.equal(url,'/api/current')
      writes.push(JSON.parse(opts.body))
      return {ok:true,status:200,json:async()=>({ok:true,save_token:'received'})}
    },
  })
  vm.runInContext(source,ctx)
  return {boot:ctx.ViewerBoot,get banner(){return banner},writes,beacons,
    edit:(title='unsaved')=>changed({reason:'edit',doc:{id:'study',title,elements:[]}})}
}

const expected = '?expect=1.10.0&expect_protocol=1&expect_build='+identity.build_id

test('a pagehide receipt follows the next edit only until a write is confirmed',async ()=>{
  const f=launch(identity,expected,identity)
  await f.boot.checkBackendHealth()
  f.boot.attachAutoSave()
  f.edit('A')
  assert.equal(f.boot.flushBeacon(),true)
  assert.equal(f.boot.flushBeacon(),false)
  assert.equal(f.boot.baseToken(),null)
  const beacon=JSON.parse(await f.beacons[0][1].text())
  assert.match(beacon.beacon_id,/^[a-f0-9]{64}$/)
  assert.equal(beacon.doc.title,'A')
  assert.equal(beacon.expected_build.build_id,identity.build_id)
  f.edit('B')
  assert.equal((await f.boot.flush()).ok,true)
  assert.equal(f.writes[0].base_token,null)
  assert.equal(f.writes[0].after_beacon,beacon.beacon_id)
  assert.equal(f.writes[0].doc.title,'B')
  f.edit('C')
  await f.boot.saveNow()
  assert.equal(f.writes[1].base_token,'received')
  assert.ok(!('after_beacon' in f.writes[1]))
})

test('a second hide with new edits uses a response-bearing write, never stacked beacons',async ()=>{
  const f=launch(identity,expected,identity)
  await f.boot.checkBackendHealth()
  f.boot.attachAutoSave()
  f.edit('A')
  f.boot.flushBeacon()
  f.edit('B')
  assert.equal(f.boot.flushBeacon(),false)
  assert.equal((await f.boot.flush()).ok,true)
  assert.equal(f.beacons.length,1)
  assert.equal(f.writes.length,1)
  assert.equal(f.writes[0].doc.title,'B')
  assert.equal(f.writes[0].after_beacon,JSON.parse(await f.beacons[0][1].text()).beacon_id)
})

for (const [label,page,query,service] of [
  ['same version, other server',identity,expected,{...identity,build_id:other}],
  ['retained page, replaced server',{...identity,build_id:other},'',identity],
  ['missing server ID',identity,expected,{version:identity.version}],
  ['missing page ID',null,'',identity],
  ['incompatible protocol',identity,expected,{...identity,build_protocol:2}],
  ['different host',identity,expected.replace(identity.build_id,other),identity],
]) {
  test('viewer keeps unsaved changes on '+label, async ()=>{
    const fixture=launch(page,query,service)
    await fixture.boot.checkBackendHealth()
    assert.match(fixture.banner.textContent,/已暂停回写/)
    assert.match(fixture.banner.textContent,/导出工程/)
    assert.ok(fixture.banner.textContent.includes(identity.build_id))
    assert.ok(fixture.banner.textContent.includes(other) || fixture.banner.textContent.includes('缺少标识')
      || fixture.banner.textContent.includes('协议 2'))
    fixture.boot.attachAutoSave()
    fixture.edit()
    const state=await fixture.boot.saveNow()
    assert.equal(state.dirty,true)
    assert.equal(state.ok,false)
    assert.equal(fixture.boot.flushBeacon(),false)
    assert.equal(fixture.beacons.length + fixture.writes.length,0)
  })
}

test('edits before the initial health response cannot race a build mismatch',async ()=>{
  const fixture=launch(identity,expected,{...identity,build_id:other})
  fixture.boot.attachAutoSave()
  fixture.edit()
  assert.equal(fixture.boot.flushBeacon(),false)
  assert.equal((await fixture.boot.flush()).dirty,true)
  assert.equal(fixture.writes.length + fixture.beacons.length,0)
})

test('matching build resumes only on explicit save and carries page identity',async ()=>{
  const remote={...identity,build_id:other}
  const fixture=launch(identity,expected,remote)
  await fixture.boot.checkBackendHealth()
  fixture.boot.attachAutoSave()
  fixture.edit()
  await fixture.boot.saveNow()
  await new Promise(resolve=>setImmediate(resolve))
  remote.build_id=identity.build_id
  await fixture.boot.checkBackendHealth()
  assert.equal(fixture.banner.style.display,'none')
  assert.equal(fixture.writes.length,0)
  assert.equal((await fixture.boot.saveNow()).ok,true)
  assert.equal(fixture.writes.length,1)
  assert.equal(fixture.writes[0].doc.title,'unsaved')
  assert.equal(fixture.writes[0].expected_build.build_id,identity.build_id)
})
