import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import vm from 'node:vm'
import {selectHostTools} from './host-catalog.mjs'

const read = name => readFileSync(new URL(name, import.meta.url), 'utf8')
const pkg = JSON.parse(read('../package.json'))
const source = read('../client.js')

// A successful Node import cannot tell whether DSH received a browser factory.
function loadClient(clipboard) {
  const loaded = []
  const window = {navigator: {clipboard}, __ModuleLoader__: {load: entry => loaded.push(entry)}}
  vm.runInNewContext(source, {window})
  assert.equal(loaded.length, 1)
  assert.equal(loaded[0].id, pkg.name)
  const state = []
  let cursor, render
  const react = {
    createElement: (tag, props, ...children) => typeof tag === 'function'
      ? tag(props) : {tag, props, children: children.flat()},
    useState(value) {
      const i = cursor++
      return [state[i] ?? value, next => { state[i] = next }]
    },
  }
  const client = loaded[0].factory(name => {
    assert.equal(name, 'react')
    return react
  })
  assert.deepEqual([...client.inject], ['slots'])
  client.apply({slots: {
    inject(name, run) {
      assert.equal(name, 'plugins.bundle.config')
      run()
    },
    register({name, key}, component) {
      assert.equal(key, pkg.name)
      assert.equal(name, 'plugins.bundle.config')
      assert.equal(render, undefined)
      render = component
    },
  }})
  return () => {
    cursor = 0
    const tree = render({view: 'page'})
    const elements = []
    function visit(child) {
      if (typeof child === 'string') return
      elements.push(child)
      child.children.forEach(visit)
    }
    visit(tree)
    return elements
  }
}

test('client export is silent outside DSH and registers on the bundle page inside DSH', () => {
  assert.equal(pkg.exports['./client'], './client.js')
  assert.ok(JSON.parse(read('./build-files.json')).files.includes('client.js'))
  assert.equal(pkg.dsh.client.platform, 'web')
  assert.ok(pkg.dsh.client.inject.includes('@deepseek-ai/dsh-client-ui-plugin-manager'))
  vm.runInNewContext(source)
  vm.runInNewContext(source, {window: {}})
  const panel = loadClient()()
  assert.ok(panel[0].props['data-figure-studio'])
  assert.equal(panel.filter(n => n.props?.['aria-pressed']).length, 1)
})

test('only an explicit click copies the selected workflow, including in the pairs profile', async () => {
  const texts = []
  const render = loadClient({writeText: async text => texts.push(text)})
  const tools = selectHostTools(JSON.parse(read('./tools.json')).tools, 'pairs')
  const find = label => render().find(n => n.tag === 'button' && n.children.includes(label))
  for (const [label, tool, detail] of [
    ['打开工作台', 'figure_open_viewer', '当前画布'],
    ['HER 与拉曼光谱', 'figure_data_pair', 'her_raman'],
    ['动力学与 DSF', 'figure_data_pair', 'reference_group'],
  ]) {
    const count = texts.length
    find(label).props.onClick()
    assert.equal(find(label).props['aria-pressed'], true)
    assert.equal(texts.length, count)
    await find('复制指令').props.onClick()
    assert.equal(texts.length, count + 1)
    assert.ok(tools.some(t => t.name === tool))
    assert.ok(texts.at(-1).includes(tool) && texts.at(-1).includes(detail))
    assert.ok(render().some(n => n.children.includes(texts.at(-1))))
  }
})

test('unavailable or rejected clipboard leaves a selectable instruction and feedback', async () => {
  for (const clipboard of [undefined, {async writeText() { throw Error('denied') }}]) {
    const render = loadClient(clipboard)
    await render().find(n => n.children.includes('复制指令')).props.onClick()
    const controls = render()
    assert.match(controls.find(n => n.props?.role === 'status').children[0], /手动复制/)
    assert.ok(controls.some(n => n.props?.style?.userSelect === 'text'))
  }
})
