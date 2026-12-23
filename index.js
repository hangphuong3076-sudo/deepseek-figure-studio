/**
 * index.js — dsh-figure-studio 的 Host 插件（DeepSeek Harness bundle 入口）。
 *
 * 依据官方文档实现：
 *   - 插件 = 导出 apply(ctx) 的模块（@deepseek-ai/cordis）
 *   - 工具 = ctx.tools.register(defineTool({...}))（@deepseek-ai/dsh-tools）
 *   - 配置 = 导出 Config 的 Schemastery schema（@deepseek-ai/schemastery）
 *
 * 本插件把 清单中的 figure_* 工具注册进 DSH 的 tool registry；每个工具的 execute
 * 把调用转发给同包内的 Python 后端 `mcp/server.py`（stdio JSON-RPC 2.0 MCP），
 * 从而完整复用已经过端到端测试的图形内核、期刊预设、光栅导出与可追溯历史。
 * 工具 schema 的单一事实来源是 `mcp/tools.json`（由 `mcp/tools_spec.py` 生成）。
 */
import { spawn, spawnSync } from 'node:child_process'
import { readFileSync, existsSync } from 'node:fs'
import http from 'node:http'
import { createInterface } from 'node:readline'
import { fileURLToPath } from 'node:url'
import path from 'node:path'
import { defineTool } from '@deepseek-ai/dsh-tools'
import Schema from '@deepseek-ai/schemastery'
import { startLlmBridge, getLlmBridgeUrl, closeLlmBridge } from './llm-bridge.js'
import { log as hostLog } from './host-log.js'
import { runtimeBuild, buildWarning, createTransport, guardedCall, mayWrite } from './mcp/host-runtime.mjs'
import { hostDescription, hostParameterDescription, selectHostTools } from './mcp/host-catalog.mjs'
import { createHostReplies, decodeHostPayload, hasReplyMode, queryElements, toolFailure } from './mcp/host-replies.mjs'

export const name = 'dsh-figure-studio'
export const inject = ['tools', 'llm', 'agentDefaultModel']

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const SERVER = path.join(__dirname, 'mcp', 'server.py')
const PACKAGE_VERSION = JSON.parse(readFileSync(path.join(__dirname, 'package.json'), 'utf8')).version
const BUILD = {version: PACKAGE_VERSION, ...runtimeBuild(__dirname)}

// ---------------------------------------------------------------------------
// 配置（cordis.yml 里 figure-studio 行的 config 字段，经 Schema 校验）
//   Config = { python: string, viewerPort: number, deepseekKeyFile: string }
// ---------------------------------------------------------------------------
// Explicit startViewer wins. A batch process should never open a native window by default.
export function viewerDefault(env = process.env) {
  if (env.CI || env.FIGURE_HEADLESS === '1' || !process.stdout.isTTY) return false
  return process.platform !== 'linux' || Boolean(env.DISPLAY || env.WAYLAND_DISPLAY)
}

export const Config = Schema.object({
  python: Schema.string().default(''),
  viewerPort: Schema.number().default(8770),
  deepseekKeyFile: Schema.string().default(''),
  startViewer: Schema.boolean().default(viewerDefault()),
  compactReplies: Schema.boolean().default(true),
  toolProfile: Schema.string().default('all'),
  llmBridgePort: Schema.number().default(8771),
  provider: Schema.string().default(''),
  model: Schema.string().default(''),
  maxTokens: Schema.number().default(8192),
})

// ---------------------------------------------------------------------------
// 工具清单：从 mcp/tools.json 同步读入（单一事实来源 = tools_spec.py）
// ---------------------------------------------------------------------------
const TOOLS = (() => {
  try {
    const raw = readFileSync(path.join(__dirname, 'mcp', 'tools.json'), 'utf8')
    return JSON.parse(raw).tools || []
  } catch (e) {
    // 读不到清单时仍加载（apply 阶段会再报中文错误），保证宿主不被静默挂掉。
    console.error('[dsh-figure-studio] 读取 mcp/tools.json 失败：', e && e.message)
    return []
  }
})()

// ---------------------------------------------------------------------------
// 常驻 Python 子进程 + JSON-RPC 客户端（stdio 逐行协议）
// ---------------------------------------------------------------------------
let cachedPython = null
let nativeWindow = null

export function resolvePython(config = {}) {
  const explicit = config.python?.trim() || process.env.FIGURE_PYTHON?.trim()
  if (explicit) return explicit
  if (cachedPython) return cachedPython
  const win = process.platform === 'win32'
  const candidates = [
    path.join(__dirname, '.venv', win ? 'Scripts/python.exe' : 'bin/python'),
    path.join(__dirname, 'runtime/python', win ? 'python.exe' : 'bin/python'),
    'python3', 'python',
  ]
  for (const bin of candidates) {
    if (path.isAbsolute(bin) && !existsSync(bin)) continue
    const probe = spawnSync(bin, ['-c', 'import sys;sys.exit(sys.version_info < (3,10))'],
      { stdio: 'ignore', windowsHide: true, timeout: 4000 })
    if (probe.status === 0) return (cachedPython = bin)
  }
  throw new Error('未找到 Python 3.10+，请配置 python 或 FIGURE_PYTHON')
}

function probeViewer(port) {
  return new Promise((resolve) => {
    let settled = false
    let timer
    const finish = (value) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      resolve(value)
    }
    const req = http.get({
      hostname: '127.0.0.1',
      port,
      path: '/api/health',
      timeout: 600
    }, (res) => {
      let raw = ''
      res.setEncoding('utf8')
      res.on('aborted', () => finish({healthy: false}))
      res.on('error', () => finish({healthy: false}))
      res.on('data', (chunk) => { if (raw.length < 8192) raw += chunk })
      res.on('end', () => {
        let body = null
        try { body = JSON.parse(raw) } catch {}
        finish({ healthy: res.statusCode === 200 && body?.ok === true, version: body?.version || null,
          build_id: body?.build_id, build_protocol: body?.build_protocol })
      })
    })
    const abort = () => { finish({healthy: false}); req.destroy() }
    if (!settled) timer = setTimeout(abort, 1000)
    req.on('timeout', abort)
    req.on('error', () => finish({ healthy: false, version: null }))
  })
}

function spawnServer(config, withViewer, firstTool) {
  const bin = resolvePython(config)
  // Only overlap startup for a known drawing request. Catalog browsing and
  // idle sessions must not pay for a renderer or gain an extra process.
  const drawing = config.startViewer === false &&
    (firstTool === 'figure_create' || firstTool === 'figure_data_pair')
  const entry = drawing ? path.join(__dirname, 'mcp', 'draw_start.py') : SERVER
  const args = [entry, '--port', String(config.viewerPort || 8770)]
  if (config.deepseekKeyFile) args.push('--key-file', config.deepseekKeyFile)
  // startViewer=true 时让 MCP 后端同进程托管可视化工作台，插件加载即出双栏 UI。
  if (withViewer) args.push('--viewer')
  const env = { ...process.env }
  if (!env.FIGURE_NODE) env.FIGURE_NODE = process.execPath
  // 把本机 llm 桥地址传给工作台后端，让窗口右栏 AI 面板零 key 复用 DSH 的 DeepSeek。
  const bridgeUrl = getLlmBridgeUrl(config)
  if (bridgeUrl) env.FIGURE_LLM_BRIDGE = bridgeUrl
  const proc = spawn(bin, args, { stdio: ['pipe', 'pipe', 'inherit'], env, windowsHide: true })
  hostLog('backend.spawn', { pid: proc.pid, port: config.viewerPort || 8770, viewer: withViewer })
  proc.once('exit', (code, signal) => hostLog('backend.exit', { pid: proc.pid, code, signal }))
  proc.once('error', err => hostLog('backend.spawn_error', { error: err?.message }))
  return createTransport(proc, createInterface({ input: proc.stdout, terminal: false }))
}

// Each apply() owns its backend. A delayed probe, a late exit or an old
// disposer must never reset another generation's initialization or requests.
function createBackend(config, ctx) {
  const startedAt = Date.now()
  const port = config.viewerPort || 8770
  let current = null
  let initializing = null
  let disposed = false
  let bridgeStarted = false

  function assertActive() {
    if (disposed) throw new Error('figure 插件已卸载，请从新会话重新打开已保存的工程。')
  }

  async function start(firstTool) {
    const health = config.startViewer ? await probeViewer(port) : null
    assertActive()
    const warning = health?.healthy ? buildWarning(BUILD, health) : null
    if (warning) {
      hostLog('viewer.build_mismatch', { port, running_build: health.build_id, expected_build: BUILD.build_id })
      ctx.logger?.warn?.(warning)
    } else if (health?.healthy) {
      hostLog('viewer.reuse', { port, version: health.version, build_id: health.build_id })
    }
    if (config.startViewer && !warning && !bridgeStarted) {
      bridgeStarted = true
      await startLlmBridge(ctx, config, {
        callLlm: callHarnessLlm, hasImage: hasImageContent, imageErr: IMAGE_UNSUPPORTED_ERROR,
      })
      assertActive()
    }
    const transport = spawnServer(config, config.startViewer && !health?.healthy, firstTool)
    current = transport
    try {
      const info = await transport.request('initialize', {
        protocolVersion: '2024-11-05', capabilities: {},
        clientInfo: { name: 'dsh-figure-studio', version: PACKAGE_VERSION },
      })
      assertActive()
      if (transport.closed) throw new Error('figure 后端在初始化时已退出')
      const mismatch = buildWarning(BUILD, info?.serverInfo || {})
      if (mismatch) throw new Error('MCP 后端与宿主不匹配。' + mismatch)
      if (config.startViewer && !warning && nativeWindow === null) {
        const url = new URL('http://127.0.0.1:' + port + '/')
        url.searchParams.set('expect', PACKAGE_VERSION)
        url.searchParams.set('expect_build', BUILD.build_id)
        url.searchParams.set('expect_protocol', String(BUILD.build_protocol))
        nativeWindow = openNativeWindow(config, url.toString())
      }
      hostLog('mcp.initialize.done', {
        ms_since_apply: Date.now() - startedAt, build_id: BUILD.build_id,
        viewer_reused: Boolean(health?.healthy && !warning), viewer_version: health?.version || null,
      })
      return transport
    } catch (error) {
      transport.stop('figure 后端初始化失败')
      throw error
    }
  }

  function ensureReady(firstTool) {
    assertActive()
    if (initializing) return initializing
    if (current && !current.closed) return Promise.resolve(current)
    initializing = start(firstTool).finally(() => { initializing = null })
    return initializing
  }

  async function call(name, args, context = {}) {
    const transport = await ensureReady(name)
    assertActive()
    return guardedCall(name, args || {}, context.exec, async params => {
      const result = await transport.request('tools/call', {name, arguments: params})
      let payload
      try {
        payload = decodeHostPayload(result?.content?.[0]?.text)
        if (typeof payload?.ok !== 'boolean') throw new Error('missing result status')
      } catch {
        throw Object.assign(new Error('figure 后端回执无法解析'), {code:'FIGURE_RPC_INTERRUPTED'})
      }
      if (!payload.ok) {
        // Full-mode tools do not expose reply_mode. Preserve their diagnostics
        // while keeping the session identity above for write protection.
        const error = toolFailure(name, payload, config.compactReplies === false ? undefined : context)
        if (payload.error_code === 'VIEWER_WRITE_UNCONFIRMED') error.code = 'FIGURE_RPC_INTERRUPTED'
        throw error
      }
      return payload
    })
  }

  function dispose() {
    disposed = true
    current?.stop('figure 插件已卸载')
  }
  return {assertActive, ensureReady, call, dispose}
}

// ---------------------------------------------------------------------------
// JSON Schema → defineTool parameters（object 顶层 → 参数名到 {type,required,description}）
// ---------------------------------------------------------------------------
function toParameters(schema, tool) {
  const props = (schema && schema.properties) || {}
  const required = new Set(Array.isArray(schema && schema.required) ? schema.required : [])
  const out = {}
  for (const [key, p] of Object.entries(props)) {
    let t = p.type
    if (Array.isArray(t)) t = t[0] // 如 ["string","array"] 取第一种
    t = t || 'string'
    const spec = {
      type: t,
      description: hostParameterDescription(tool, key, p),
    }
    // DSH 的 harness.defineTool 只接受受限 JSON Schema 子集，两条硬约束：
    //   1) 非必填参数必须整个省略 required，写成 required:false 会被拒绝
    //      → JsonSchemaError: parameters.<name>.required must be true when present
    //   2) object 类型必须显式给出布尔 additionalProperties
    //      → JsonSchemaError: parameters.<name>.additionalProperties must be explicitly true or false
    if (required.has(key)) spec.required = true
    if (t === 'object') {
      // 开放对象：doc / data / inline 的真实结构交给 Python 后端校验，此处不做嵌套约束
      spec.additionalProperties = true
    } else if (t === 'array' && p.items && p.items.type) {
      const itemType = Array.isArray(p.items.type) ? p.items.type[0] : p.items.type
      spec.items = { type: itemType }
      if (itemType === 'object') spec.items.additionalProperties = true
    }
    out[key] = spec
  }
  return out
}

function renderText(_args, value) {
  return [{ type: 'text', text: typeof value === 'string' ? value : JSON.stringify(value) }]
}

// 打开原生窗口（native_viewer.py：pywebview → Chrome/Edge --app → 默认浏览器兜底）。
// 独立子进程、脱离父进程生命周期；窗口由用户关闭，插件卸载不强行杀掉 GUI。
function openNativeWindow(config, url) {
  try {
    const bin = resolvePython(config)
    const native = path.join(__dirname, 'mcp', 'native_viewer.py')
    const proc = spawn(bin, [native, '--url', url, '--wait-health',
      '--phase', '正在启动绘图服务…'], { stdio: 'ignore', detached: true })
    hostLog('window.spawn', { pid: proc.pid, url })
    proc.on('exit', (code, signal) => {
      hostLog('window.exit', { pid: proc.pid, code, signal })
      if (nativeWindow === proc) nativeWindow = null
    })
    proc.on('error', (err) => {
      hostLog('window.spawn_error', { error: err && err.message })
      if (nativeWindow === proc) nativeWindow = null
    })
    proc.unref()
    return proc
  } catch (err) {
    hostLog('window.spawn_error', { error: err && err.message })
    console.error('[dsh-figure-studio] 打开原生窗口失败：', err && err.message)
    return null
  }
}

// ---------------------------------------------------------------------------
// 复用 DSH 自带模型连接（ctx.llm）：figure_review 的模型路径不再需要插件自持 key。
// ---------------------------------------------------------------------------
// 审阅上下文由服务端 FigAI.buildReviewMessages 统一构建，避免 Host 再维护一份信息更少的提示。

// DSH 0.2.2 的接口是 prepareCall/stream（异步 chunk 流），不是 OpenAI chat 方法。
// 系统提示独立传 system；本桥只实现 text block，再消费 text-delta。
// 本机桥没有实现 OpenAI image_url 到 DSH image block 的协议转换，带图必须本地报错。
function figureRoute(ctx, config) {
  const custom = config && config.provider && config.model
  const current = !custom && ctx.agentDefaultModel &&
    typeof ctx.agentDefaultModel.currentSelection === 'function'
    ? ctx.agentDefaultModel.currentSelection()
    : null
  const provider = custom ? config.provider : current && current.provider
  const model = custom ? config.model : current && current.model
  if (!provider || !model) {
    throw new Error('尚未选中 DSH 默认模型；请先在 DSH 中选择模型，或在绘图插件配置中同时填写 provider 与 model')
  }
  return { provider, model }
}

const IMAGE_UNSUPPORTED_ERROR = '当前 DSH 模型桥仅支持文本消息，不支持图像输入；未发起模型请求。请改用结构化文档审阅或支持 image_url 的直连模型'

function hasImageContent(messages) {
  return messages.some((message) => {
    const content = message && message.content
    return Array.isArray(content) && content.some((part) => part && (
      part.type === 'image_url' || part.type === 'image' || part.type === 'input_image' || part.image_url
    ))
  })
}

function harnessMessages(messages) {
  if (hasImageContent(messages)) throw new Error(IMAGE_UNSUPPORTED_ERROR)
  const system = []
  const out = []
  for (const message of messages) {
    const role = message && message.role
    const content = message && message.content
    const text = typeof content === 'string'
      ? content
      : (Array.isArray(content) ? content : []).map((part) => part && part.type === 'text' ? part.text : '').join('')
    if (role === 'system') {
      system.push(text)
      continue
    }
    out.push({
      role: role === 'assistant' ? 'assistant' : role === 'developer' ? 'developer' : 'user',
      content: [{ type: 'text', text }],
      source: role === 'assistant' ? { kind: 'model' } : { kind: 'dsh-figure-studio' },
    })
  }
  return { system: system.join('\n\n'), messages: out }
}

function harnessError(reason) {
  if (reason && (reason.kind === 'error' || reason.kind === 'aborted')) {
    const failure = reason.failure || {}
    throw new Error(failure.message || ('DSH 模型请求失败（' + reason.kind + '）'))
  }
}

// ---------------------------------------------------------------------------
// 模型请求进度（真实阶段，绝不伪造百分比）：
//   model_pending  已收到 /chat 请求，等待模型调用准备
//   model_prepare  正在 prepareCall
//   model_stream   正在消费 text-delta（只统计真实收到的增量段数/字符数，
//                  不假设模型 token 总量，因此不显示百分比）
//   model_complete 模型流正常终结
//   model_error    请求失败（错误原因原样记录，不伪装完成）
// 仅当 /chat body 携带 request_id（由窗口前端 settings.js 的 fetch 钩子附加，
// 只走本机桥，不进 DeepSeek 官方参数）时记录；GET /progress?request_id=
// 供 viewer.py /api/ai/progress 轻量轮询。任务表只保留最近有限条，
// 不保存 messages / key 等请求内容。
// ---------------------------------------------------------------------------
async function consumeHarnessStream(stream, progress, requireStop = false) {
  const parts = []
  const textIndexes = new Set()
  let finish = null
  for await (const chunk of stream) {
    if (!chunk || !chunk.type) continue
    if (chunk.type === 'text-delta') {
      if (!textIndexes.has(chunk.index)) {
        textIndexes.add(chunk.index)
        parts.push(chunk.text)
      } else {
        parts[parts.length - 1] += chunk.text
      }
      if (progress && typeof progress.delta === 'function') {
        progress.delta(typeof chunk.text === 'string' ? chunk.text : '')
      }
    } else if (chunk.type === 'block-end' && chunk.block && chunk.block.type === 'text') {
      if (!textIndexes.has(chunk.index)) {
        textIndexes.add(chunk.index)
        parts.push(chunk.block.text || '')
      }
    } else if (chunk.type === 'finish') {
      finish = chunk.reason
      harnessError(finish)
    }
  }
  if (!finish) throw new Error('DSH 模型响应没有终态 finish 事件')
  // A truncated JSON response can contain a complete-looking sub-array.
  // Never submit it for extraction, even when its prefix parses.
  if (requireStop && finish.kind !== 'stop') {
    const error = new Error('结构化审阅未完整结束')
    error.code = finish.kind === 'max-tokens' ? 'REVIEW_TRUNCATED' : 'REVIEW_INCOMPLETE'
    throw error
  }
  if (finish.kind !== 'stop' && finish.kind !== 'tool-calls' && finish.kind !== 'max-tokens') {
    throw new Error('DSH 模型响应未完成（' + finish.kind + '）')
  }
  const text = parts.join('')
  if (!text.trim()) throw new Error('DSH 模型没有返回文本内容')
  return text
}

async function callHarnessLlm(ctx, messages, config, progress, onRoute, {requireStop = false} = {}) {
  if (!ctx.llm || typeof ctx.llm.stream !== 'function') {
    if (progress) progress.fail(new Error('当前 DSH 没有可用的 llm 流式服务'))
    throw new Error('当前 DSH 没有可用的 llm 流式服务')
  }
  const route = figureRoute(ctx, config)
  const input = harnessMessages(messages)
  const maxTokens = config && isFinite(config.maxTokens) && config.maxTokens > 0
    ? Math.round(config.maxTokens)
    : 8192
  let call = null
  if (progress) progress.phase('model_prepare', '正在准备模型调用（prepareCall）')
  if (typeof ctx.llm.prepareCall === 'function') {
    call = await ctx.llm.prepareCall({ ...route, maxTokens })
  }
  if (typeof onRoute === 'function') {
    onRoute({
      provider: (call && call.config && call.config.provider) || route.provider,
      model: (call && call.config && call.config.model) || route.model,
    })
  }
  const streamInput = { ...(call ? call.config : { ...route, maxTokens }), ...input, purpose: 'figure-studio' }
  const stream = call && typeof call.stream === 'function'
    ? call.stream(streamInput)
    : ctx.llm.stream(streamInput)
  try {
    const text = await consumeHarnessStream(stream, progress, requireStop)
    if (progress) progress.phase('model_complete', '模型返回完成')
    return text
  } catch (err) {
    if (progress) progress.fail(err)
    throw err
  }
}


function reviewDocumentContext(doc) {
  const elements = Array.isArray(doc && doc.elements) ? doc.elements : []
  const emptyChart = (element) => {
    const chart = element && element.chart
    const inline = chart && chart.data && chart.data.inline
    const rows = Array.isArray(inline) ? inline
      : (inline && Array.isArray(inline.rows) ? inline.rows : [])
    return element && element.type === 'chart' && (!chart || !chart.chartType || !rows.length)
  }
  return {
    id: (doc && doc.id) || '',
    title: (doc && doc.title) || '',
    canvas: (doc && doc.canvas) || {},
    elements: elements.filter((e) => e && typeof e === 'object').map((e) => {
      const empty = emptyChart(e)
      return {
        id: e.id,
        type: e.type,
        name: e.name || e.label || null,
        parent_id: e.parent_id || null,
        children: Array.isArray(e.children) ? e.children : undefined,
        visible: e.visible !== false,
        bbox_mm: e.transform || e.bbox_mm || null,
        style: empty ? null : (e.style || null),
        chart_context: empty
          ? `### ${e.id}（空图位：尚未放入图表，没有曲线、数据或系列；不要对它改系列样式）`
          : undefined,
        text: e.text == null ? null : String(e.text),
      }
    }),
    panels: Array.isArray(doc && doc.panels) ? doc.panels : [],
    anchors: Array.isArray(doc && doc.anchors) ? doc.anchors : [],
    scientific_contract: doc && doc.meta && doc.meta.scientific_contract
      ? doc.meta.scientific_contract
      : null,
    statistics_by_chart: elements.filter((e) => e && e.type === 'chart' &&
      !emptyChart(e) && e.chart.statistics)
      .map((e) => ({ id: e.id, statistics: e.chart.statistics })),
  }
}

async function buildHarnessReviewMessages(args, backend) {
  const request = { doc: args && args.doc, build_messages_only: true }
  if (args && args.journal_id) request.journal_id = args.journal_id
  const built = await backend.call('figure_review', request)
  const messages = built && built.messages
  if (!Array.isArray(messages) || !messages.length) {
    throw new Error('figure_review 后端未返回审阅 messages，无法构建 DSH 结构化审阅上下文')
  }
  const contextualMessages = [...messages, {
    role: 'user',
    content: '审阅用结构化 FigureDocument 上下文（style/font、bbox_mm 与 text 均为文档值，不是像素观察）：\n' +
      JSON.stringify(reviewDocumentContext(args && args.doc)),
  }]
  if (hasImageContent(contextualMessages)) {
    throw new Error('审阅上下文包含图像，已停止 DSH 文本模型请求；请移除附图后重试')
  }
  return contextualMessages
}

// ---------------------------------------------------------------------------
// apply：注册 figure_* 工具（当前含科学论证合同与科学审计工具）
// ---------------------------------------------------------------------------
export function apply(ctx, config = {}) {
  config = { ...config, startViewer: config.startViewer ?? viewerDefault() }
  const backend = createBackend(config, ctx)
  hostLog('apply.start', { ...BUILD, start_viewer: config.startViewer !== false })
  if (!Array.isArray(TOOLS) || TOOLS.length === 0) {
    ctx.logger?.error?.('[dsh-figure-studio] 未找到 mcp/tools.json，figure_* 工具未注册')
    return
  }

  const replies = createHostReplies()
  const compact = config.compactReplies !== false
  const selected = selectHostTools(TOOLS, config.toolProfile)
  for (const tool of selected) {
    const parameters = toParameters(tool.inputSchema, compact ? tool : null)
    if (mayWrite(tool.name)) {
      parameters.retry_after_check = {type:'string', description:'回执丢失且已核对目标后，填原操作编号。'}
    }
    if (compact && hasReplyMode(tool)) {
      parameters.reply_mode = { type: 'string', description: 'full 取完整数据，默认 compact' }
    }
    if (compact && ['figure_templates','figure_journals'].includes(tool.name)) {
      parameters.detail_id = { type: 'string', description: '仅查指定 ID 完整详情' }
    }
    const canQuery = compact && tool.name === 'figure_anchors'
    if (canQuery) {
      parameters.element_query = { type: 'object', additionalProperties: true,
        description: '改查元素 {id?,type?,text?,offset?}。文字/名称/图题/显式轴名区分大小写，翻页传 next_offset。' }
    }
    const isReview = tool.name === 'figure_review'
    ctx.tools.register(defineTool({
      name: tool.name,
      description: compact ? hostDescription(tool) : tool.description,
      parameters,
      output: {
        // DSH 的 schema DSL 要求：type:'object' 必须显式声明 additionalProperties 布尔值
        // → 否则 JsonSchemaError: schema.additionalProperties must be explicitly true or false
        schema: { type: 'object', additionalProperties: true },
        render: compact ? replies.render : renderText,
      },
      async execute(input, exec) {
        backend.assertActive()
        const args = compact ? replies.expand(input, exec, tool.name) : input
        // Search the same authorized snapshot without a backend round trip or a new reference.
        if (canQuery && Object.hasOwn(args, 'element_query')) return queryElements(args.doc, args.element_query)
        const run = async options => {
          const payload = await backend.call(tool.name, options, {input, exec})
          return compact ? replies.prepare(tool.name, input, exec, payload) : payload
        }
        // Only this text route is authorized for a DSH review. Never replay
        // the original arguments (including images) through another provider.
        if (isReview) {
          const review = {doc: args.doc}
          if (args.journal_id) review.journal_id = args.journal_id
          let stage = 'context'
          try {
            const messages = await buildHarnessReviewMessages(review, backend)
            backend.assertActive()
            stage = 'prepare'
            const text = await callHarnessLlm(ctx, messages, config, null,
              () => { stage = 'stream' }, {requireStop: true})
            stage = 'parse'
            return await run({ ...review, model_response: text })
          } catch (err) {
            backend.assertActive()
            if (err?.code === 'REVIEW_TRUNCATED') stage = 'truncated'
            hostLog('review.offline', {stage})
            const fallback = await run({ ...review, offline_only: true })
            return {...fallback, via: 'offline', review_failure: {
              stage, next_action: '本次仅提供离线规则结果，未转直连或发送附图。如需模型复核，请确认后另行发起。'
            }}
          }
        }
        return run(args)
      },
    }))
  }

  hostLog('tools.registered', { count: selected.length, tools: selected.map(tool => tool.name) })

  // 卸载时杀掉常驻 Python 子进程（ctx.effect 的 disposer）。
  ctx.effect(() => {
    return () => {
      backend.dispose()
      replies.clear()
      closeLlmBridge(config)
    }
  })

  ctx.logger?.info?.('[dsh-figure-studio] 已注册 %d 个 figure_* 工具（后端 %s）', selected.length, SERVER)

  // 插件加载时立即拉起后端；startViewer=true 时可视化双栏工作台以「原生窗口」打开。
  if (config.startViewer !== false) {
    backend.ensureReady()
      .then(() => ctx.logger?.info?.('[dsh-figure-studio] 绘图后端已就绪'))
      .catch((err) => ctx.logger?.warn?.('[dsh-figure-studio] 可视化工作台启动失败：%s', err && err.message))
  }
}
