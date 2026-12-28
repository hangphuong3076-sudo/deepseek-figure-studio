// Process-local transport. Never share pending RPCs, timers or readiness across backends.
import { createHash, randomUUID } from 'node:crypto'
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { homedir } from 'node:os'
import { performance } from 'node:perf_hooks'

export function runtimeBuild(root) {
  try {
    const raw = readFileSync(path.join(root, 'mcp', 'build-files.json'))
    const spec = JSON.parse(raw)
    if (spec.build_protocol !== 1 || !Array.isArray(spec.files) || !spec.files.length ||
        spec.files.some(f => /[:\\]/.test(f) || f.split('/').some(s => !s || s === '.' || s === '..'))) {
      throw new Error('invalid build file list')
    }
    const hash = createHash('sha256').update(raw)
    for (const file of spec.files) {
      hash.update(createHash('sha256').update(readFileSync(path.join(root, file))).digest())
    }
    return {build_id: hash.digest('hex').slice(0, 20), build_protocol: spec.build_protocol}
  } catch {
    return {build_id: null, build_protocol: null}
  }
}

export function buildWarning(expected, running) {
  const matches = expected.build_id && expected.build_protocol &&
    expected.build_id === running.build_id && expected.build_protocol === running.build_protocol &&
    expected.version === running.version
  if (matches) return null
  const describe = v => [v.version || '未知版本', v.build_id || '缺少构建标识',
    '协议 ' + (v.build_protocol ?? '未知')].join(' / ')
  return '工作台与插件的构建无法确认一致。插件 ' + describe(expected) +
    '，运行中 ' + describe(running) + '。请保存当前工程，再关闭旧工作台并重新打开，或为新实例另选端口。'
}

// The same host may re-import the plugin on reload. Keep only hashes and
// random receipt IDs, never raw paths, document contents or credentials.
const registry = Symbol.for('dsh-figure-studio.pending-writes.v1')
const writes = globalThis[registry] ??= new Map()
const writeTargets = new Map([
  ['figure_save_project', 'path'], ['figure_export', 'out_path'],
  ['figure_export_bundle', 'output_directory'], ['figure_data_pair', 'output_directory'],
  ['figure_xrd_analyze', 'out_path'], ['figure_open_viewer', 'doc'],
])
export const mayWrite = name => writeTargets.has(name)

const digest = value => createHash('sha256').update(JSON.stringify(value)).digest('hex')

// Match the six significant digits of server._export_filename (%g). The
// renderer rounds full-page SVG dimensions to three decimal places first.
function filenameNumber(value) {
  const n = Number(Number(value).toPrecision(6))
  return n >= 1e6 || (n > 0 && n < 1e-4)
    ? n.toExponential().replace(/e([+-])(\d)$/, 'e$10$2') : String(n)
}

function exportDestination(params) {
  const {panel_id, dpi, format} = params
  const doc = params.doc || {}
  const clean = (v, fallback) => String(v).replace(/[\\/:*?"<>|\s]+/gu,'_').replace(/^[._]+|[._]+$/g,'') || fallback
  const title = clean(doc.title || doc.id || 'figure', 'figure')
  const fmt = String(format).toLowerCase()
  const canvas = doc.canvas || {}
  const resolution = filenameNumber(dpi == null || dpi === '' ? canvas.dpi || 300 : dpi)
  const tail = '_' + resolution + 'dpi.' + (fmt === 'jpeg' ? 'jpg' : fmt)
  if (panel_id != null) {
    // Exact cropped bounds are only available after rendering. Keep a
    // scope alias for matching generated names without a second render.
    const type = doc.elements?.find?.(el => el?.id === panel_id)?.type || 'panel'
    return path.resolve(title + '_' + type + '-' + clean(panel_id, 'scope') + '_*mm' + tail)
  }
  const mm = value => filenameNumber(Math.round(Number(value || 0) * 1000) / 1000)
  return path.resolve(title + '_' + mm(canvas.width_mm) + 'x' + mm(canvas.height_mm) + 'mm' + tail)
}

function ambiguous(id, reason) {
  const error = new Error('FIGURE_WRITE_UNCONFIRMED ' + reason +
    '。写入可能已完成，未自动重试。请先核对目标文件、result.json 或工作台当前版本。' +
    '如仍需写入，改用新路径，或确认后传 retry_after_check=' + id + '。')
  return Object.assign(error, {code:'FIGURE_WRITE_UNCONFIRMED', operation_id:id, retry_unchanged:false})
}

export async function guardedCall(name, args, exec, send) {
  if (!mayWrite(name)) return send(args)
  const {retry_after_check: confirm, ...params} = args
  const field = writeTargets.get(name)
  const target = params[field]
  if (!target && name !== 'figure_export') {
    if (confirm !== undefined) throw new Error('FIGURE_RECEIPT_INVALID 缺少原写入目标。')
    return send(params)
  }
  let dest = name === 'figure_open_viewer' ? 'viewer' :
    typeof target === 'string' ? path.resolve(target.replace(/^~(?=[\\/])/, () => homedir())) :
    exportDestination(params)
  if (process.platform === 'win32') dest = dest.toLowerCase()
  const owner = exec?.agent?.session?.id
  const keyOf = target => digest([typeof owner === 'string' ? owner : '', name, target])
  const key = keyOf(dest)
  const now = Date.now()
  for (const [k, v] of writes) if (v.until && v.until <= now) writes.delete(k)
  let priorKey = key, scopeKey
  if (name === 'figure_export' && target) {
    const scoped = dest.replace(/_[\d.e+-]+x[\d.e+-]+mm_(?=[\d.e+-]+dpi\.[a-z]+$)/, '_*mm_')
    if (scoped !== dest) {
      scopeKey = keyOf(scoped)
      if (!writes.has(key) && writes.has(scopeKey)) priorKey = scopeKey
    }
  } else if (name === 'figure_export' && params.panel_id != null && !writes.has(key)) {
    for (const [k, record] of writes) if (record.scopeKey === key) { priorKey = k; break }
  }
  const prior = writes.get(priorKey)
  if (prior && !prior.until) throw new Error('FIGURE_WRITE_PENDING 该目标仍在写入，请等待本次调用结束。')
  if (confirm !== undefined && !prior) throw new Error('FIGURE_RECEIPT_INVALID 确认编号与当前会话及目标不符，未重新写入。')
  if (!prior && writes.size >= 256) throw new Error('写入确认记录已满，请先核对未完成的任务。')
  // Bind the receipt to the expanded request, including edits that retain the
  // document id or revision. A deliberate new write gets a separate challenge.
  const signature = digest([key, field === 'doc' ? params : {...params, [field]:undefined}])
  if (prior) {
    const changed = signature !== prior.signature
    if (changed && prior.next?.signature !== signature) prior.next = {signature, id:randomUUID()}
    const expected = changed ? prior.next.id : prior.id
    if (confirm !== expected) throw ambiguous(expected, changed ?
      '上次写入未确认，本次内容或目标已变化，请重新核对后再决定是否覆盖' : '上次调用未收到回执')
    writes.delete(priorKey)
  }
  const record = {id:randomUUID(), signature, scopeKey}
  writes.set(key, record)
  try {
    const result = await send(params)
    writes.delete(key)
    return result
  } catch (err) {
    if (err?.code === 'FIGURE_RPC_INTERRUPTED') {
      record.until = Date.now() + 45 * 60 * 1000
      throw ambiguous(record.id, err.message)
    }
    // A rejected replacement does not tell us whether the original write
    // completed. Keep the protection, but never reuse a consumed receipt.
    writes.delete(key)
    if (prior) writes.set(priorKey, {...prior, id:randomUUID(), next:undefined})
    throw err
  }
}

export function createTransport(proc, lines, {initMs = 30000, requestMs = 240000,
  maxPending = 256, maxQueuedBytes = 64 * 1024 * 1024} = {}) {
  let nextId = 1
  let closed = false
  const pending = new Map()
  // Only requests still waiting for a writable pipe count against the byte
  // budget. A single direct instrument upload may legitimately be larger.
  const queued = new Map()
  let queuedBytes = 0
  let blocked = false
  let earliestIssued = Infinity

  function unsent(code, message) {
    return Object.assign(new Error(code + ' ' + message + '。本次请求未发送。'), {code})
  }

  function interrupted(message) {
    return Object.assign(new Error(message), {code:'FIGURE_RPC_INTERRUPTED'})
  }

  function finish(id, error, result) {
    const item = pending.get(id)
    if (!item) return
    pending.delete(id)
    if (!pending.size) earliestIssued = Infinity
    clearTimeout(item.timer)
    if (error) item.reject(error)
    else item.resolve(result)
  }
  function stop(message, kill = true) {
    if (closed) return
    closed = true
    if (blocked) proc.stdin.off('drain', resume)
    for (const id of pending.keys()) {
      // Only writes handed to the pipe need an ambiguous-write receipt.
      finish(id, queued.has(id) ? unsent('FIGURE_RPC_NOT_SENT', message)
        : interrupted(message))
    }
    queued.clear()
    queuedBytes = 0
    try { lines.close?.() } catch {}
    if (kill) {
      try { proc.stdin?.end() } catch {}
      try { proc.kill() } catch {}
    }
  }
  // I/O can run before due timers. Keep a cheap lower bound, refreshing it
  // only when reached because the earliest request may have already finished.
  function stopIfOverdue(now) {
    if (now < earliestIssued) return false
    earliestIssued = Infinity
    for (const [id, item] of pending) {
      if (queued.has(id)) continue
      if (now >= item.deadline) {
        stop('figure 后端请求超时')
        return true
      }
      earliestIssued = Math.min(earliestIssued, item.deadline)
    }
    return false
  }
  proc.once('exit', () => stop('figure 后端进程已退出', false))
  proc.once('close', () => stop('figure 后端进程已关闭', false))
  proc.on('error', () => stop('figure 后端进程异常'))
  lines.on('error', () => stop('figure 后端输出读取失败'))
  lines.once('close', () => stop('figure 后端输出已关闭'))
  proc.stdout.on('error', () => stop('figure 后端输出中断'))
  proc.stdin.on?.('error', () => stop('figure 后端输入中断'))
  proc.stdin.once?.('close', () => stop('figure 后端输入已关闭'))
  lines.on('line', line => {
    if (closed) return
    let msg
    try { msg = JSON.parse(line) } catch { return }
    if (!pending.has(msg?.id) || queued.has(msg.id)) return
    if (stopIfOverdue(performance.now())) return
    const error = msg.error
    if (('jsonrpc' in msg && msg.jsonrpc !== '2.0') ||
        ('error' in msg) === ('result' in msg) ||
        ('error' in msg && (!Number.isInteger(error?.code) || typeof error.message !== 'string'))) {
      finish(msg.id, interrupted('figure 后端回执格式异常'))
    } else if (!error) {
      finish(msg.id, null, msg.result)
    } else if ([-32700, -32600, -32601, -32602].includes(error.code)) {
      // Only errors known to precede dispatch can safely release a write.
      finish(msg.id, new Error(error.message))
    } else {
      // The Python RPC layer can fail serializing a result after a write.
      finish(msg.id, interrupted('figure 后端返回 RPC 错误（' + error.code + '）'))
    }
  })

  function write(line, deadline) {
    earliestIssued = Math.min(earliestIssued, deadline)
    try {
      // A false return means this line was accepted. Hold subsequent lines
      // until drain and never submit the first one a second time.
      const ready = proc.stdin.write(line, err => { if (err) stop('figure 后端写入失败') })
      if (ready === false && !closed) {
        blocked = true
        proc.stdin.once('drain', resume)
      }
    } catch {
      stop('figure 后端写入失败')
    }
  }
  function dequeue(id, item) {
    queued.delete(id)
    queuedBytes -= item.bytes
  }
  function expire(id) {
    const request = pending.get(id)
    if (!request) return
    const remaining = request.deadline - performance.now()
    if (remaining > 0) {
      request.timer = setTimeout(expire, Math.ceil(remaining), id)
      return
    }
    const item = queued.get(id)
    if (item) {
      dequeue(id, item)
      finish(id, unsent('FIGURE_RPC_NOT_SENT', '请求在等待后端接收时超时'))
    } else {
      // The pipe accepted the request. Its effects may already be durable.
      stop('figure 后端请求超时')
    }
  }
  function resume() {
    blocked = false
    for (const [id, item] of queued) {
      // A delayed drain callback can run before an already-due timer.
      const now = performance.now()
      if (stopIfOverdue(now)) return
      const {deadline} = pending.get(id)
      if (now >= deadline) {
        expire(id)
        continue
      }
      dequeue(id, item)
      write(item.line, deadline)
      if (blocked || closed) break
    }
  }
  function request(method, params) {
    if (closed) throw unsent('FIGURE_RPC_NOT_SENT', 'figure 后端已关闭，请重新发起调用')
    if (pending.size >= maxPending) {
      return Promise.reject(unsent('FIGURE_RPC_BUSY', '待处理请求已满，请等待现有任务完成'))
    }
    const id = nextId++
    const line = JSON.stringify({jsonrpc:'2.0', id, method, params}) + '\n'
    const bytes = blocked ? Buffer.byteLength(line) : 0
    const now = performance.now()
    if (stopIfOverdue(now)) {
      return Promise.reject(unsent('FIGURE_RPC_NOT_SENT', 'figure 后端请求超时'))
    }
    if (blocked && queuedBytes + bytes > maxQueuedBytes) {
      return Promise.reject(unsent('FIGURE_RPC_BUSY', '后端繁忙，排队数据过多，请等待现有任务完成'))
    }
    return new Promise((resolve, reject) => {
      const timeout = method === 'initialize' ? initMs : requestMs
      const deadline = now + timeout
      const timer = setTimeout(expire, timeout, id)
      pending.set(id, {resolve, reject, timer, deadline})
      if (blocked) {
        queued.set(id, {line, bytes})
        queuedBytes += bytes
      } else write(line, deadline)
    })
  }
  return {request, stop, get closed() { return closed }}
}
