// Exercise the registered tool without DSH, child processes, sockets or model credentials.
// node --experimental-vm-modules --test test_host_review_route.mjs
import test from 'node:test'
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { loadHost, serverInfo } from './host-test-fixture.mjs'

async function offlineHost(scenario) {
  const calls = []
  const streams = []
  function spawn() {
    const child = new EventEmitter()
    child.kill = () => child.emit('exit', 0, null)
    child.stdout = new EventEmitter()
    child.stdin = {end() {}, write(line) {
      const req = JSON.parse(line)
      const args = req.params.arguments
      let value = {ok:true}
      if (args) {
        calls.push(args)
        if (args.build_messages_only) value.messages = [{role:'user', content:'synthetic text'}]
        else if (args.offline_only) value = {ok:true, mode:'fallback', items:[]}
        else if (args.model_response && scenario === 'stop') value = {ok:true, mode:'model', via:'harness', items:[]}
        else value = {ok:false, error:'invalid structured response'}
      }
      const result = req.method === 'initialize' ? {serverInfo} : {content:[{text:JSON.stringify(value)}]}
      queueMicrotask(() => child.stdout.emit('line', JSON.stringify({id:req.id, result})))
      return true
    }}
    return child
  }
  const start = await loadHost(spawn)
  const llm = {async *stream(input) {
    streams.push(input)
    if (scenario === 'interrupted') throw Error('simulated disconnect')
    // Even syntactically valid content is unsafe after token exhaustion.
    yield {type:'text-delta', index:0, text:scenario === 'parse' ? 'invalid' : '[]'}
    yield {type:'finish', reason:{kind:scenario === 'max-tokens' ? scenario : 'stop'}}
  }}
  const registry = start({}, scenario === 'unavailable' ? null : llm)
  return {calls, streams, registry}
}

for (const [scenario, stage] of Object.entries({
  'max-tokens':'truncated', 'parse':'parse', 'interrupted':'stream', 'unavailable':'prepare', 'stop':null,
})) {
  test('DSH text review stays on its authorized route: ' + scenario, async () => {
    const {calls, streams, registry} = await offlineHost(scenario)
    try {
      const doc = {canvas:{width_mm:10}, elements:[]}
      const reply = await registry.figure_review.execute({doc, png_base64:'SYNTHETIC_IMAGE'},
        {agent:{session:{id:'review'}}})
      assert.equal(streams.length, scenario === 'unavailable' ? 0 : 1)
      assert.ok(!JSON.stringify({streams,calls}).includes('SYNTHETIC_IMAGE'))
      assert.ok(calls.every(a => !('png_base64' in a)))
      assert.equal(calls.filter(a => 'model_response' in a).length, ['parse','stop'].includes(scenario) ? 1 : 0)
      assert.equal(calls.filter(a => a.offline_only).length, stage ? 1 : 0)
      assert.equal(reply.via, stage ? 'offline' : 'harness')
      assert.equal(reply.mode, stage ? 'fallback' : 'model')
      if (stage) assert.equal(reply.review_failure.stage, stage)
    } finally {
      registry.dispose()
    }
  })
}
