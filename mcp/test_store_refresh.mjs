import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {test} from 'node:test'
import vm from 'node:vm'

const scripts = ['lib/storage', 'viewer_static/app/store'].map(path =>
  new vm.Script(readFileSync(new URL('./' + path + '.js', import.meta.url), 'utf8'), {filename:path}))
const turn = () => new Promise(resolve => setImmediate(resolve))

function page(entries = new Map()) {
  const counts = {opens:0, reads:0}
  const localStorage = {
    getItem(key) { if (key === 'figstore.projects') counts.reads++; return entries.get(key) ?? null },
    setItem(key, value) { if (key.endsWith('__probe')) counts.opens++; entries.set(key, value) },
    removeItem(key) { entries.delete(key) }
  }
  const h = (tag, opts = {}, children = []) => ({
    children, text:opts.text,
    set innerHTML(value) { this.children = [] },
    appendChild(child) { this.children.push(child) }
  })
  const env = vm.createContext({localStorage, Ui:{h, button:() => h('button')}})
  scripts.forEach(s => s.runInContext(env))
  const panel = h('div')
  const titles = () => Array.from(panel.children.at(-1).children, row => row.children[0]?.children[0].text)
  return Object.assign(env, {counts, panel, titles})
}

test('boot, mount and queued refresh share one open and one read, never cache results', async () => {
  const {Store, FigStore, panel, counts} = page()
  const start = Store.attach()
  const eager = FigStore.open()
  Store.mount(panel)
  await Promise.all([start, eager, Store.refreshList()])
  assert.deepEqual(counts, {opens:1, reads:1})
  await Promise.all([Store.refreshList(), Store.refreshList(), Store.refreshList()])
  assert.equal(counts.reads, 2)
  await Store.refreshList()
  await Store.refreshList()
  assert.equal(counts.reads, 4)
})

test('manual saves, deletes and completed writes from a second page appear on refresh', async () => {
  const entries = new Map()
  const first = page(entries), second = page(entries)
  await Promise.all([first.Store.attach(), second.Store.attach()])
  first.Store.mount(first.panel)
  first.App = {doc:{id:'a', title:'first', elements:[], meta:{updated:'2026-03-01'}}}
  await first.Store.save()
  await turn()
  assert.deepEqual(first.titles(), ['first'])
  second.App = {doc:{id:'b', title:'second', elements:[], meta:{updated:'2026-03-02'}}}
  await second.Store.save()
  await first.Store.refreshList()
  assert.deepEqual(first.titles(), ['second', 'first'])
  await second.Store.deleteProject('a')
  await first.Store.refreshList()
  assert.deepEqual(first.titles(), ['second'])
  await first.Store.deleteProject('b')
  await turn()
  assert.equal(first.panel.children.at(-1).children[0].text, '暂无已保存的工程')
})

test('late success and failure cannot replace a newer list, failed reads can retry', async () => {
  const {Store, FigStore, panel, titles} = page()
  await Store.attach()
  Store.mount(panel)
  await turn()
  for (const fail of [false, true]) {
    let finish
    FigStore.listProjects = () => new Promise((resolve, reject) => {
      finish = () => fail ? reject(Error('old error')) : resolve([{id:'old'}])
    })
    const pending = Store.refreshList()
    await turn()
    FigStore.listProjects = async () => [{id:'new'}]
    await Store.refreshList()
    finish()
    await pending
    assert.deepEqual(titles(), ['new'])
    assert.equal(panel.children.at(-1).textContent, undefined)
  }
  FigStore.listProjects = async () => { throw Error('read error') }
  await Store.refreshList()
  assert.match(panel.children.at(-1).textContent, /read error/)
  FigStore.listProjects = async () => [{id:'recovered'}]
  await Store.refreshList()
  assert.deepEqual(titles(), ['recovered'])
})

test('an opening failure is shared by concurrent callers but never prevents retry', async () => {
  const {FigStore, localStorage} = page()
  const adapter = FigStore.adapters.localStorage()
  const save = localStorage.setItem
  localStorage.setItem = () => { throw Error('blocked') }
  const first = adapter.open()
  assert.equal(adapter.open(), first)
  await assert.rejects(first, /blocked/)
  localStorage.setItem = save
  assert.equal(await adapter.open(), 'localstorage')
})
