// Run with node --test and Playwright installed. CHROME_PATH optionally selects system Chrome.
// No local server, input files or network needed.
import test from 'node:test'
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import { existsSync } from 'node:fs'

const require = createRequire(import.meta.url)
test('export dialog measures visible chart frames and rotated titles in the chosen scope', async t => {
  let chromium
  try { ({chromium} = require('playwright')) }
  catch (e) {
    if (e.code === 'MODULE_NOT_FOUND') return t.skip('Playwright is not installed')
    throw e
  }
  if (!process.env.CHROME_PATH && !existsSync(chromium.executablePath())) {
    return t.skip('Install Playwright Chromium or set CHROME_PATH')
  }
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_PATH || undefined, headless: true,
    args: ['--disable-background-networking', '--disable-component-update', '--disable-sync']
  })
  t.after(() => browser.close())
  const page = await browser.newPage({ offline: true, viewport: {width: 960, height: 600} })
  page.setDefaultTimeout(4000)
  const errors = []
  page.on('pageerror', e => errors.push(String(e)))
  for (const path of ['lib/figdoc', 'lib/palette', 'lib/data', 'lib/render', 'lib/export', 'viewer_static/app/export']) {
    await page.addScriptTag({path: fileURLToPath(new URL(path + '.js', import.meta.url))})
  }
  await page.evaluate(() => {
    const handlers = {}
    window.messages = []
    window.App = {
      stage: {}, on: (event, fn) => { handlers[event] = fn },
      status: message => messages.push(message), selection: () => ['plot']
    }
    window.draw = ({x = 6, visible = true, xlabel = 'X', ylabel = 'Y', zoom = 4, rotation = 0} = {}) => {
      const doc = FigDoc.create({width_mm: 120, height_mm: 90})
      const plot = FigData.makeChartElement({columns: ['X','Y'], rows: [[1,2],[2,3]]},
        {chart_type: 'scatter', mapping: {x:'X', y:'Y'}})
      Object.assign(plot, {id:'plot', name:'测试图', transform:{x, y:6, w:108, h:78}, visible})
      Object.assign(plot.chart.axes, {xLabel: xlabel, yLabel: ylabel})
      if (rotation) {
        doc.elements.push({id:'group', type:'panel', children:['plot'],
          transform:{x:0, y:0, w:120, h:90, rotation}, style:{}, panelLayout:{}})
        plot.parent_id = 'group'
      }
      doc.elements.push(plot)
      const svg = new DOMParser().parseFromString(FigRender.toSVG(doc, {compactMarks:true}), 'image/svg+xml').documentElement
      svg.setAttribute('width', 120 * zoom)
      svg.setAttribute('height', 90 * zoom)
      App.stage.svgEl?.remove()
      document.body.prepend(svg)
      App.stage.svgEl = svg
      App.doc = doc
      handlers['doc:changed']()
    }
    Exporter.mount()
    draw()
    Exporter.open()
  })
  const notice = page.locator('[data-export-clipping]')
  const scope = page.locator('[data-export-dialog] select')
  const draw = options => page.evaluate(opts => window.draw(opts), options)
  assert.equal(await scope.inputValue(), 'panel')
  await draw({x:20})
  assert.equal(await notice.isVisible(), false, 'the chart is its own export viewport')
  await scope.selectOption('canvas')
  assert.match(await notice.textContent(), /测试图.*图框.*右.*移入导出范围/)
  await draw({x:20, visible:false})
  assert.equal(await notice.isVisible(), false)
  await draw({x:12})
  assert.equal(await notice.isVisible(), false, 'exactly touching the edge is allowed')
  await draw({rotation:90})
  assert.match(await notice.textContent(), /图框.*上、下/)
  await scope.selectOption('panel')
  assert.equal(await notice.isVisible(), false, 'chart export omits parent rotation')
  await scope.selectOption('canvas')
  await draw({xlabel:'中文'.repeat(40)})
  assert.match(await notice.textContent(), /横轴标题.*左、右.*缩短/)
  await draw({ylabel:'Temperature '.repeat(10), zoom:0.8})
  assert.match(await notice.textContent(), /纵轴标题.*上、下.*减小字号/)
  assert.equal(await page.getByRole('button', {name:/^导出 /}).isEnabled(), true)
  await draw({})
  assert.equal(await notice.textContent(), '')
  await page.evaluate(() => {
    window.fetch = async () => ({json: async () => ({
      ok:true, path:'sample.svg', bytes:1024,
      export_bounds:{issues:[{message:'点位被裁切，行号 [0, 1]。'}]}
    })})
  })
  await page.locator('input[name=export-save-mode]').last().check()
  await page.getByRole('button', {name:/^导出 /}).click()
  await page.getByText(/点位被裁切/).waitFor()
  assert.equal(await page.locator('[data-pair-check]').count(), 0)
  await page.keyboard.press('Escape')
  await page.evaluate(async () => {
    draw({x:-8})
    FigExport.download = () => {}
    await Exporter.quickExport('svg')
  })
  assert.ok((await page.evaluate(() => messages)).some(m => /图框.*左/.test(m)))
  assert.deepEqual(errors, [])
})
