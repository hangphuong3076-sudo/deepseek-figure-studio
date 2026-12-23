// Load the real registration code with injectable stdio and zero live DSH dependencies.
import assert from 'node:assert/strict'
import vm from 'node:vm'
import { readFileSync, existsSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import path from 'node:path'
import * as catalog from './host-catalog.mjs'
import * as replies from './host-replies.mjs'
import * as runtime from './host-runtime.mjs'

const entry = new URL('../index.js', import.meta.url)
const root = path.dirname(fileURLToPath(entry))
export const serverInfo = {
  ...runtime.runtimeBuild(root), version: JSON.parse(readFileSync(path.join(root,'package.json'))).version
}

export async function loadHostModule(spawn, options = {}) {
  const schema = () => ({default(){}})
  const stubs = {
    'node:child_process': {spawn, spawnSync:options.spawnSync || (() => assert.fail('unexpected child'))},
    'node:fs': {readFileSync, existsSync:options.existsSync || existsSync}, 'node:http': {default:options.http || {}},
    'node:readline': {createInterface:options.createInterface || (({input}) => input)},
    'node:url': {fileURLToPath}, 'node:path': {default:path},
    '@deepseek-ai/dsh-tools': {defineTool: x=>x},
    '@deepseek-ai/schemastery': {default:{object:x=>x, string:schema, number:schema, boolean:schema}},
    './llm-bridge.js': {startLlmBridge:options.bridge || (()=>assert.fail('unexpected bridge')),
      getLlmBridgeUrl:()=>null, closeLlmBridge(){}},
    './host-log.js':{log(){}}, './mcp/host-catalog.mjs':catalog, './mcp/host-replies.mjs':replies,
    './mcp/host-runtime.mjs':runtime,
  }
  const ctx = vm.createContext({process:options.process || {env:{FIGURE_HEADLESS:'1'},stdout:{isTTY:false},platform:process.platform},
    URL, setTimeout, clearTimeout})
  const mod = new vm.SourceTextModule(readFileSync(entry, 'utf8'), {
    context:ctx, initializeImportMeta(meta) { meta.url = entry.href },
  })
  await mod.link(id => new vm.SyntheticModule(Object.keys(stubs[id]), function () {
    for (const [key,value] of Object.entries(stubs[id])) this.setExport(key, value)
  }, {context:ctx}))
  await mod.evaluate()
  return mod.namespace
}

export async function loadHost(spawn, options = {}) {
  const plugin = await loadHostModule(spawn, options)
  return (config = {}, llm = null) => {
    const registry = {warnings:[]}
    plugin.apply({tools:{register:t=>{ registry[t.name]=t }}, effect:f=>{ registry.dispose=f() },
      logger:{warn:m=>registry.warnings.push(m)}, llm},
      {python:'mock', viewerPort:8791, startViewer:false, provider:'mock', model:'test', ...config})
    return registry
  }
}
