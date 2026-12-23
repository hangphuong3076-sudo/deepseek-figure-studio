// Preserve the canonical tool result. Referenced lineage requests also ask the
// backend for a compact audit so the host never has to clone all row mappings.
// A reference names one immutable snapshot in one DSH session, never "the last doc".
import { AsyncResource } from 'node:async_hooks'
import { randomUUID } from 'node:crypto'
import path from 'node:path'
import { homedir } from 'node:os'
import { isDeepStrictEqual } from 'node:util'

const refKey = 'figure_ref'
function projectPath(value) {
  if (typeof value !== 'string' || !value) return
  const target = path.resolve(value.replace(/^~(?=[\\/])/, () => homedir()))
  return process.platform === 'win32' ? target.toLowerCase() : target
}
const own = (obj, key) => obj != null && Object.hasOwn(obj, key)
const pick = (obj, names) => Object.fromEntries(names.filter(k => own(obj, k)).map(k => [k, obj[k]]))
const text = data => [{ type: 'text', text: typeof data === 'string' ? data : JSON.stringify(data) }]
// Applies to the UTF-8 text sent to a session, never the host's canonical
// result. Leave enough room for the complete standard tool catalog.
const COMPACT_BYTES = 12 * 1024

// DSH rejects negative zero in its lossless-JSON validator. The canonical
// JSON representation is 0. Preserve strings, source bytes and all nonzero
// measurements. Avoid a slow per-node reviver for ordinary large reports.
export function decodeHostPayload(raw) {
  if (!/-0(?:\.0+)?(?:[eE][+-]?\d+)?(?=[,\s}\]]|$)/.test(raw)) return JSON.parse(raw)
  return JSON.parse(raw, (_, v) => Object.is(v, -0) ? 0 : v)
}

// DSH-only read path. Never search serialized documents: historical labels,
// source rows and deleted elements are not valid edit targets.
export function queryElements(doc, query) {
  if (!doc?.canvas || !Array.isArray(doc.elements)) throw new Error('请传入有效的 doc。')
  if (!query || typeof query !== 'object' || Array.isArray(query) ||
      Object.keys(query).some(k => !['id','type','text','offset'].includes(k))) {
    throw new Error('element_query 只接受 {id?,type?,text?,offset?}。')
  }
  for (const field of ['id','type','text']) {
    if (own(query, field) && (typeof query[field] !== 'string' || !query[field].trim())) {
      throw new Error('element_query.' + field + ' 必须是非空字符串。')
    }
  }
  const {id, type, text, offset = 0} = query
  if (!Number.isSafeInteger(offset) || offset < 0) throw new Error('element_query.offset 必须是非负整数。')
  const elements = []
  let total = 0
  for (const e of doc.elements) {
    if ((id && e.id !== id) || (type && e.type !== type)) continue
    const {axes, characterization} = e.chart || {}
    const labels = {name:e.name, text:e.text, title:axes?.title,
      xLabel:characterization?.x_label || axes?.xLabel, yLabel:characterization?.y_label || axes?.yLabel,
      y2Label:axes?.y2?.label}
    if (text && !Object.values(labels).some(v => typeof v === 'string' && v.includes(text))) continue
    total++
    if (total <= offset || elements.length >= 12) continue
    const item = pick(e, ['id','type','parent_id','transform','visible'])
    if (e.chart?.chartType) item.chart_type = e.chart.chartType
    for (const [key, value] of Object.entries(labels)) {
      if (typeof value !== 'string') continue
      if (id || value.length <= 160) item[key] = value
      else {
        let start = Math.max(0, (text ? value.indexOf(text) : 0) - 40)
        // Avoid splitting a supplementary character at either edge.
        if (start && value.codePointAt(start - 1) > 0xffff) start--
        let end = start + 160
        if (value.codePointAt(end - 1) > 0xffff) end++
        item[key] = (start ? '…' : '') + value.slice(start, end) + (end < value.length ? '…' : '')
        item.truncated = true
      }
    }
    elements.push(item)
  }
  const end = offset + elements.length
  return {ok:true, revision:doc.history?.at(-1)?.rev ?? null, total, elements,
    next_offset:end < total ? end : null}
}

// Only literal, non-structural edits are safe to summarize by target ID.
// Anchors, selectors and mixed transactions retain the original overview.
function editTargets(elements, args) {
  if (!own(args?.doc, refKey) || !Array.isArray(args.ops) || !args.ops.length) return
  const ids = new Set()
  for (const op of args.ops) {
    if (!['set_text','set_chart_properties'].includes(op?.op) || !Array.isArray(op.targets)) return
    for (const id of op.targets) {
      if (typeof id !== 'string' || id.startsWith('@')) return
      ids.add(id)
    }
  }
  if (!ids.size || ids.size > 60) return
  // Keep a nearly complete overview if the scope and retrieval hint could
  // cost more than the few omitted labels.
  if (elements.length <= 60 && elements.length - ids.size < 4) return
  const targets = elements.filter(e => ids.has(e.id))
  if (targets.length === ids.size) return targets
}

function docSummary(doc, edits) {
  const elements = doc.elements || []
  const history = doc.history || []
  // Keep the overview bounded, in document order. A newly appended chart
  // must be addressable even after dozens of labels or panel backgrounds.
  const targets = editTargets(elements, edits)
  const visible = targets || elements.slice(0, 60)
  if (!targets && elements.length > visible.length) {
    const chart = elements.findLastIndex(e => e.type === 'chart')
    if (chart >= visible.length) visible[visible.length - 1] = elements[chart]
  }
  return {
    ...pick(doc, ['id', 'title', 'canvas']),
    revision: history.at(-1)?.rev,
    ...(targets && {scope:'edit_targets'}),
    element_count: elements.length,
    elements: visible.map(e => {
      const entry = pick(e, ['id', 'type', 'name', 'parent_id', 'text', 'transform'])
      // Omit a whole label instead of clipping a sign, unit or instruction.
      // The immutable reference supports exact retrieval by element ID.
      for (const key of ['name', 'text']) {
        if (typeof entry[key] !== 'string') continue
        const bytes = Buffer.byteLength(entry[key])
        if (bytes > 1024) {
          delete entry[key]
          entry[key + '_omitted_bytes'] = bytes
        }
      }
      if (e.chart) {
        const {chartType, mapping, axes, statistics, data} = e.chart
        entry.chart = {chartType, mapping, axes, statistics,
          rows: data?.inline?.rows?.length, line_order: data?.source_info?.line_order}
      }
      return entry
    }),
    omitted_elements: elements.length - visible.length,
    anchor_count: doc.anchors?.length || 0,
  }
}

function sessionId(exec) {
  // Some compatible hosts reuse agent IDs across conversations.
  const id = exec?.agent?.session?.id
  return typeof id === 'string' && id.trim() ? id : null
}

export function hasReplyMode(tool) {
  return ['figure_create', 'figure_load_project', 'figure_schematic', 'figure_open_instrument',
    'figure_templates', 'figure_journals', 'figure_open_data', 'figure_create_chart', 'figure_ms_figure',
    'figure_history', 'figure_lineage', 'figure_export_bundle', 'figure_data_pair', 'figure_revert', 'figure_apply_edits',
    'figure_check', 'figure_scientific_audit', 'figure_render', 'figure_export',
    'figure_recolor', 'figure_panel_layout', 'figure_add_anchor', 'figure_place', 'figure_apply_journal',
    'figure_scientific_contract', 'figure_fit_peaks', 'figure_fit_eis', 'figure_analyze_bet'].includes(tool.name)
}

function lookupSummary(lookup) {
  if (!Array.isArray(lookup?.matches) || own(lookup, 'omitted_matches')) return lookup
  // A query containing just element_id can match all rows. Large aggregates
  // also repeat every underlying row inside each match.point and points[].
  const {points, matches, ...meta} = lookup
  const limit = 6
  if (matches.length <= limit && !matches.some(m => m.source_rows?.length > limit)) return lookup
  return {...meta, omitted_matches: Math.max(0, matches.length - limit),
    point_count: points?.length, detail_hint: '仅列匹配摘要，逐行查 source_row，完整聚合点用 reply_mode=full。',
    matches: matches.slice(0,limit).map(m => {
      const {point, source_rows, ...rest} = m
      return {...rest, source_row_count: source_rows?.length, source_rows: source_rows?.slice(0,limit)}
    })}
}

// Keep whole metadata lines in their original order, preferring acquisition
// settings. Cutting a number or unit in half could change its meaning.
function compactSource(source) {
  let result = source
  if (Array.isArray(source?.row_gaps) && source.row_gaps.length > 8) {
    const {row_gaps, ...rest} = source
    result = {...rest, row_gap_count: row_gaps.length,
      row_hint: '按 source_row 查询 figure_lineage 的 sheet_row，完整映射用 reply_mode=full。'}
  }
  const headers = source?.headers
  if (!Array.isArray(headers)) return result
  const important = [], other = []
  for (let i = 0; i < headers.length && important.length < 8; i++) {
    const line = headers[i]
    if (typeof line !== 'string' || line.length > 1024) continue
    const group = /laser|wavelength|exposure|accumulation|integration|intensity|shift|激光|波长|曝光|累积|积分|强度|位移/i.test(line)
      ? important : other
    if (group.length < 8) group.push(i)
  }
  let budget = 1024 - 2
  const selected = []
  for (const i of [...important, ...other]) {
    const bytes = Buffer.byteLength(JSON.stringify(headers[i])) + (selected.length ? 1 : 0)
    if (bytes > budget) continue
    budget -= bytes
    selected.push(i)
    if (selected.length === 8) break
  }
  if (selected.length === headers.length) return result
  return {...result, headers: selected.sort((a,b) => a-b).map(i => headers[i]),
    headers_omitted: headers.length - selected.length,
    headers_hint: '仅列部分完整原文，全部表头用 reply_mode=full。'}
}

function boundedHeaders(items) {
  let budget = 1024
  return items.map(item => {
    if (typeof item?.header !== 'string') return item
    const {header, ...rest} = item
    if (header.length <= budget) {
      const bytes = Buffer.byteLength(JSON.stringify(header))
      if (bytes <= budget) {
        budget -= bytes
        return item
      }
    }
    return {...rest, header_omitted_bytes: Buffer.byteLength(header)}
  })
}

function compactEvidence(semantics) {
  if (!Array.isArray(semantics?.evidence)) return semantics
  return {...semantics, evidence: boundedHeaders(semantics.evidence)}
}

function summary(name, payload, args) {
  // The host still receives the complete image. Never expose a truncated SVG
  // as a usable document or let its markup displace the layout verdict.
  if (name === 'figure_render' && typeof payload.svg === 'string' && payload.rendered_layout) {
    const bytes = Buffer.byteLength(payload.svg)
    if (bytes > 2048) {
      const {svg, ...preview} = payload
      return {...preview, svg_omitted_bytes: bytes,
        detail_hint: '仅列自动检查，未目检。完整 SVG 用 reply_mode=full。'}
    }
  }
  if (['figure_open_data', 'figure_create_chart'].includes(name) && payload.source_info) {
    return {...payload, source_info: compactSource(payload.source_info)}
  }
  if (name === 'figure_templates' || name === 'figure_journals') {
    const list = name.slice('figure_'.length)
    const items = payload[list]
    if (!Array.isArray(items)) return payload
    if (args?.detail_id) {
      const matching = items.filter(entry => entry.id === args.detail_id)
      if (!matching.length) throw new Error('没有匹配的 detail_id，请查看当前筛选条件下的 ID。')
      return {...payload, [list]: matching}
    }
    if (args?.reply_mode === 'full' || items.length <= 3) return payload
    const fields = list === 'templates'
      ? ['id','name','chart_type','capability','can_apply']
      : ['id','name','width_mm','height_mm','base_font_pt','min_font_pt','dpi_min','dpi_recommended']
    return {...payload, [list]: items.map(item => pick(item, fields)),
      detail_hint: '传 detail_id 查看指定项的完整规则，或 reply_mode=full 取全部详情。'}
  }
  if (['figure_load_project', 'figure_history'].includes(name) && Array.isArray(payload.history)) {
    const history = payload.history.slice(-20).map(item => {
      const entry = pick(item, ['rev', 'ts', 'label', 'source', 'base_rev', 'kind', 'revert_to', 'revert_kind', 'operation_types'])
      if (item?.checkpoint === true) entry.checkpoint = true
      if (Array.isArray(item?.ops)) {
        entry.operation_types = [...new Set(item.ops.map(op => op?.op).filter(op => typeof op === 'string'))]
      }
      return entry
    })
    const cursor = payload.history.length > 20 ? history[0]?.rev : payload.next_before_rev
    const origin = payload.doc?.meta?.history_origin?.rev ?? payload.origin_rev
    return {...payload, history,
      origin_rev: origin, history_count: payload.history_count ?? payload.history.length,
      next_before_rev: cursor ?? null, history_hint: cursor != null
        ? '查更早记录用 figure_history，before_rev 传 next_before_rev。'
        : '已至最早记录。操作明细用 reply_mode=full。'}
  }
  if (name === 'figure_lineage' && Array.isArray(payload.charts)) {
    const {charts, history, ...rest} = payload
    return {...rest, lookup: lookupSummary(payload.lookup), history_count: history?.length ?? rest.history_count,
      charts: charts.map(c => pick(c, ['element_id', 'chart_type', 'status', 'error', 'coverage',
        'row_count', 'glyph_count', 'row_mapping_status', 'mapping', 'statistics_scope',
        'mapped_row_count', 'excluded_row_count',
        'value_comparison', 'issues'])),
      detail_hint: '单行用 lookup={element_id,source_row}（0 起始），完整明细用 reply_mode=full'}
  }
  if (name === 'figure_export_bundle' && payload.result_path && Array.isArray(payload.changes)) {
    const {changes, ...rest} = payload
    // These compatibility aliases can duplicate every input path and layout
    // warning. A caller's own uncertainty field may differ and must survive.
    if (Array.isArray(rest.sources) && isDeepStrictEqual(rest.source, rest.sources)) delete rest.source
    if (Array.isArray(rest.uncertainty) && isDeepStrictEqual(rest.audit_uncertainty, rest.uncertainty)) {
      delete rest.audit_uncertainty
    }
    return {...rest, changes_count: changes.length, detail_hint: '完整修改记录见 result_path'}
  }
  if (name === 'figure_data_pair' && payload.ok === true && payload.status === 'ready_for_review'
      && payload.output_directory && payload.replay?.recipe) {
    // Replaying a styled project includes both original and current snapshots.
    // Never present a truncated replay object as a usable recipe.
    const {replay, ...report} = payload
    if (report.metrics) report.metrics = compactSource(report.metrics)
    if (report.semantics) report.semantics = compactEvidence(report.semantics)
    return {...report, recipe: replay.recipe, labels: replay.labels,
      detail_hint: '完整表头、判定依据、复现配置和文件指纹见 output_directory 下的 pair.json。'}
  }
  return payload
}

// A failed pair has no pair.json. Keep every backend decision and recovery
// instruction. Search terms are literal matches only, never a new diagnosis.
function compactPairFailure(payload, diagnostic, message) {
  const original = diagnostic.conflicts
  if (!Array.isArray(original)) return message
  diagnostic.conflicts = boundedHeaders(original)
  diagnostic.conflicts.forEach((item, i) => {
    if (item === original[i]) return
    const header = original[i].header
    if (i === 0 && header === payload.header && typeof message === 'string') {
      message = message.replace('「' + header + '」', '「表头原文已省略」')
    }
    const terms = []
    for (const match of header.matchAll(/normali[zs](?:ation|ed)|derivative|baseline|absorbance|transmittance|wavelength|归一化|标准化|求导|导数|微分|基线|吸光度|透过率|波长/gi)) {
      terms.push(match[0])
      if (terms.length === 3) break
    }
    if (terms.length) item.header_terms = terms
    diagnostic.header_hint = '部分表头已省略，请按 field 在原表核对。header_terms 仅供查找，不能据此推断处理状态。'
  })
  return message
}

// Fallback for unusually large, already summarized replies. Only add whole
// values. In particular a partial repair_ops, path or replay would be unsafe.
function boundedJSON(value, limit, failure = false) {
  const raw = JSON.stringify(value)
  if (Buffer.byteLength(raw) <= limit) return raw
  const reduced = {__proto__:null, compact_omitted:true, compact_hint:failure
    ? '部分诊断已省略，先核对原始输入及执行状态，勿盲目重试。需完整诊断时用 reply_mode=full。'
    : '摘要有省略，请核对宿主完整返回值及警告。勿重复写入。新调用可用 reply_mode=full。' +
      (value.doc?.figure_ref ? '查元素用 figure_anchors 的 element_query。' : '')}
  let remaining = limit - Buffer.byteLength(JSON.stringify(reduced))
  function add(key, item, cap = remaining) {
    if (item === undefined || own(reduced, key)) return
    // JSON.stringify({key:value}) minus braces plus one comma. Count
    // escaped strings, separators and multi-byte characters on the wire.
    const cost = Buffer.byteLength(JSON.stringify({[key]: item})) - 1
    if (cost > Math.min(cap, remaining)) return
    remaining -= cost
    reduced[key] = item
  }
  for (const key of ['doc','data','table']) {
    if (own(value[key], refKey)) add(key, value[key])
  }
  for (const key of ['ok','status','error_code','retry_unchanged','reference_unavailable',
    'doc_state','cache_warning','project_sha256','base_project_sha256','applied','next_action',
    'field','line','column','recipe','output_directory','delivery_files','result_path','path','error','error_omitted_bytes',
    'doc_hint','data_hint','table_hint','usage','scientific_ready','human_visual_review','svg_omitted_bytes','detail_hint']) {
    add(key, value[key], 2048)
  }
  if (value.annotations) {
    add('annotations', value.annotations, 2048)
    if (!reduced.annotations) add('annotations', {status:value.annotations.status, details_omitted:true})
  }
  const review = value.rendered_layout
  if (review) {
    add('rendered_layout', review, 3072)
    if (!reduced.rendered_layout && Array.isArray(review.issues)) {
      add('rendered_layout', {...pick(review, ['status','overlap_mm','dpi']),
        issues_omitted: review.issues.length})
    }
  }
  // Keep short diagnostics even after a very large one. Report omissions
  // explicitly, never present a dropped list as an empty all-clear.
  for (const key of ['errors','warnings','conflicts']) {
    const items = value[key]
    if (!Array.isArray(items)) continue
    let bytes = Math.min(3072, remaining - 96)
    const kept = []
    const codes = new Set()
    for (const item of items) {
      const cost = Buffer.byteLength(JSON.stringify(item)) + 1
      if (cost > bytes) {
        const code = item?.error_code || item?.code
        if (typeof code === 'string' && code.length <= 80 && codes.size < 6) codes.add(code)
        continue
      }
      bytes -= cost
      kept.push(item)
    }
    if (kept.length < items.length) add(key + '_omitted', items.length - kept.length)
    if (kept.length || !items.length) add(key, kept)
    if (codes.size) add(key + '_omitted_codes', [...codes], 512)
  }
  const overview = value.overview
  if (Array.isArray(overview?.elements)) {
    add('overview', overview, 4096)
    if (!reduced.overview) {
      const minimal = pick(overview, ['revision','scope','element_count','omitted_elements','anchor_count'])
      add('overview', {...minimal, elements:overview.elements.map(e => pick(e,['id','type']))}, 4096)
      if (!reduced.overview) add('overview', {...minimal, elements:[], omitted_elements:overview.element_count})
    }
  }
  for (const key of ['checks','svg_compatibility','layout_audit','limitations','history']) {
    add(key, value[key])
  }
  for (const [key, item] of Object.entries(value)) {
    // A page cursor without its records could cause a caller to skip history.
    if (['next_before_rev','history_hint'].includes(key) && !reduced.history) continue
    if (!own(reduced, key + '_omitted')) add(key, item)
  }
  return JSON.stringify(reduced)
}

// Legacy ToolError responses can be plain text. Match only known diagnostics
// from the relevant tool and defer to any structured backend instructions.
function recoveryHint(name, payload, input) {
  if (['figure_check','figure_scientific_audit','figure_export','figure_export_bundle'].includes(name) &&
      ['issue','needs_review'].includes(payload.rendered_layout?.status) &&
      (!payload.next_action || payload.next_action === 'review_layout')) {
    return {next_action:'review_layout', retry_unchanged:false,
      usage: payload.rendered_layout.status === 'issue'
        ? '核对 issues 和 overlap_mm（如有），调整标注或画布后再做 figure_check。勿改测量值。'
        : '检查未完成，先核对 issues 和渲染环境，再做 figure_check，勿判为通过。'}
  }
  if (payload.error_code || payload.next_action || typeof payload.error !== 'string') return
  if (['figure_open_data','figure_create_chart'].includes(name) && payload.error.startsWith('TXT ')) {
    return {next_action:'review_source', retry_unchanged:false,
      usage:'核对原文件编码、双列数值和 # 注释。勿删测点、补值或将测量行改成注释。'}
  }
  if (name === 'figure_create_chart' && input?.point_errors != null &&
      (/^(point_errors 需要|逐点误差棒适用|误差列须独立)/.test(payload.error) ||
       /(?:^|：)第 \d+ 行误差须为非负有限数$/.test(payload.error))) {
    return {next_action:'review_point_errors', retry_unchanged:false,
      usage:'核实长表中独立于 x、y 的非负误差半宽列和 SD/SEM/95CI 类型。依据不足时询问，勿猜值或去掉误差棒。'}
  }
}

// Never attach an entire failed doc, raw rows, credentials or a stack trace.
export function toolFailure(name, payload, {input, exec} = {}) {
  const compact = input?.reply_mode !== 'full' && sessionId(exec) && hasReplyMode({name})
  const diagnostic = {...(compact && recoveryHint(name, payload, input)),
    ...pick(payload, ['error_code', 'status', 'field', 'line', 'column', 'next_action',
    'retry_unchanged', 'suggested_line_order', 'suggested_mapping', 'suggested_group',
    'suggested_chart_type', 'element_ids', 'candidates', 'conflicts', 'annotations', 'warnings',
    'usage', 'repair_ops', 'rendered_layout', 'scientific_ready', 'human_visual_review'])}
  if (Array.isArray(payload.errors) && payload.errors.some(e => e !== payload.error)) {
    diagnostic.errors = payload.errors
  }
  let message = payload.error || payload.warnings?.[0]?.message || ('figure 工具 ' + name + ' 执行失败')
  if (compact && name === 'figure_data_pair' && payload.status === 'needs_input') {
    message = compactPairFailure(payload, diagnostic, message)
  }
  if (compact) {
    const bytes = Buffer.byteLength(String(message))
    if (bytes > 2048 && bytes + 1 + Buffer.byteLength(JSON.stringify(diagnostic)) > COMPACT_BYTES) {
      diagnostic.error_omitted_bytes = bytes
      message = '错误原文过长，已省略。请先核对输入与执行状态，勿盲目重试。需完整诊断时用 reply_mode=full。'
    }
    if (Object.keys(diagnostic).length) {
      return new Error(message + '\n' + boundedJSON(diagnostic, COMPACT_BYTES - Buffer.byteLength(String(message)) - 1, true))
    }
  }
  return new Error(Object.keys(diagnostic).length ? message + '\n' + JSON.stringify(diagnostic) : message)
}

export function createHostReplies({maxEntries = 24, maxBytes = 64 * 1024 * 1024,
  idleMs = 45 * 60 * 1000, clock = Date.now} = {}) {
  const snapshots = new Map()
  let size = 0
  let sequence = 0
  // DSH detaches and freezes the return value before rendering. Its per-call
  // arguments are shared by execute() and render(), and never reused by DSH.
  // Keep the compact intent for late render callbacks after disposal. The
  // weak keys do not retain input arguments, table rows or document bodies.
  const calls = new WeakMap()
  // Only copy the small version receipt. The source snapshot itself may be
  // evicted while the kernel is executing an edit.
  const bases = new WeakMap()
  let generation = 0

  // One alarm per nonempty cache. Create it in the host's initialization
  // context so it cannot pin the caller's async-local session for 45 minutes.
  // Injected clocks advance only under caller control.
  const startTimer = clock === Date.now &&
    AsyncResource.bind(delay => setTimeout(onExpiry, delay).unref(), 'FigureSnapshotExpiry')
  let timer
  let wakeAt = Infinity
  function onExpiry() {
    timer = undefined
    wakeAt = Infinity
    expire()
  }
  function scheduleExpiry(at) {
    if (!startTimer || at === wakeAt) return
    if (timer) clearTimeout(timer)
    wakeAt = at
    timer = Number.isFinite(at)
      ? startTimer(Math.max(1, Math.min(0x7fffffff, Math.ceil(at - clock()))))
      : undefined
  }

  function remove(id) {
    size -= snapshots.get(id).bytes
    snapshots.delete(id)
  }
  function expire() {
    const now = clock()
    // Reads can extend a lease. Keep the early alarm rather than rearming
    // on every access, then recalculate the next deadline when it fires.
    if (timer && now < wakeAt) return
    let next = Infinity
    // A delayed first render can insert an older result after a newer one.
    for (const [id, record] of snapshots) {
      if (now - record.access >= idleMs) remove(id)
      else next = Math.min(next, record.access + idleMs)
    }
    scheduleExpiry(next)
  }
  // Plan the whole replacement first. A large upload that cannot fit must
  // not evict any snapshots while trying. The global cap stays unchanged.
  function planEviction({owner, order}, incomingDocId, bytes) {
    if (snapshots.size < maxEntries && size + bytes <= maxBytes) return []
    const groups = new Map()
    for (const [id, item] of snapshots) {
      if (!groups.has(item.owner)) groups.set(item.owner, {ids: [], bytes: 0, drafts: new Map()})
      const group = groups.get(item.owner)
      group.ids.push(id)
      group.bytes += item.bytes
      // Only a newer result for this document in this session can replace
      // its latest unsaved revision. Display and read order are independent.
      if (item.kind !== 'doc' || item.saved ||
          (item.owner === owner && incomingDocId && item.docId === incomingDocId &&
            item.sequence < order)) continue
      const key = item.docId || item // No identity evidence: keep unknown drafts distinct.
      const last = group.drafts.get(key)
      if (!last || item.sequence > snapshots.get(last).sequence) group.drafts.set(key, id)
    }
    for (const group of groups.values()) {
      const protectedIds = new Set(group.drafts.values())
      group.count = group.ids.length
      group.ids = group.ids.filter(id => !protectedIds.has(id))
      group.ids.sort((a,b) => snapshots.get(a).lastUse - snapshots.get(b).lastUse)
    }
    let total = size + bytes
    const evict = []
    while (snapshots.size - evict.length >= maxEntries || total > maxBytes) {
      const byBytes = total > maxBytes
      const usage = g => byBytes ? g?.bytes || 0 : g?.count || 0
      // The requester can reclaim its own quota or borrow from a session
      // using more than its projected share. Break ties against the requester.
      let group = groups.get(owner)
      let largest = usage(group) + (byBytes ? bytes : 1)
      for (const [other, candidate] of groups) {
        if (other !== owner && candidate.count > 1 && candidate.ids.length && usage(candidate) > largest) {
          group = candidate
          largest = usage(candidate)
        }
      }
      if (!group?.ids.length) return null
      // Prefer recoverable copies. Keep LRU order within each class.
      const saved = group.ids.findIndex(id => snapshots.get(id).saved)
      const [id] = group.ids.splice(saved < 0 ? 0 : saved, 1)
      const freed = snapshots.get(id).bytes
      group.count--
      group.bytes -= freed
      total -= freed
      evict.push(id)
    }
    return evict
  }
  function keep(value, kind, call, state) {
    const raw = JSON.stringify(value)
    const bytes = Buffer.byteLength(raw)
    if (bytes > maxBytes || maxEntries < 1) return {reason: 'size_limit'}
    expire()
    const evict = planEviction(call, kind === 'doc' && !state.saved && state.docId, bytes)
    if (!evict) return {reason: 'session_capacity'}
    for (const id of evict) remove(id)
    const id = kind + '_' + randomUUID()
    snapshots.set(id, {owner: call.owner, kind, raw, bytes, access: call.preparedAt,
      sequence: call.order, lastUse: call.order, ...state})
    size += bytes
    scheduleExpiry(Math.min(wakeAt, call.preparedAt + idleMs))
    return {ref: {[refKey]: id},
      pressure: evict.length > 0 || snapshots.size >= maxEntries * .8 || size >= maxBytes * .8}
  }
  function read(input, kind, owner) {
    if (!own(input, refKey)) return input
    if (Object.keys(input).length !== 1 || typeof input[refKey] !== 'string') {
      throw new Error('FIGURE_REF_INVALID 引用对象只允许 figure_ref，编辑请使用 figure_apply_edits。')
    }
    expire()
    const id = input[refKey]
    const record = snapshots.get(id)
    if (!owner || !record || owner !== record.owner || kind !== record.kind) {
      const action = kind === 'doc'
        ? '用 figure_load_project 加载已保存工程，有保存时的 project_sha256 就传给 expected_sha256。未保存的修改无法从旧引用恢复。'
        : '请用原导入工具重开同一文件，核对版本、工作表与表头或数据块。'
      throw new Error('FIGURE_REF_EXPIRED 引用不在本会话或已过期。' + action + '勿重试旧引用。')
    }
    record.access = clock()
    record.lastUse = ++sequence
    return JSON.parse(record.raw)
  }

  function expand(args, exec, name) {
    const {reply_mode, detail_id, ...request} = args || {}
    if (reply_mode != null && !['compact','full'].includes(reply_mode)) {
      throw new Error('reply_mode 只能是 compact 或 full')
    }
    const owner = sessionId(exec)
    // A raw-programmatic document retains the full legacy return unless
    // explicitly opted in. A session reference defaults to a bounded reply.
    if (['figure_lineage', 'figure_history'].includes(name) && (reply_mode === 'compact' ||
        (own(request.doc, refKey) && reply_mode !== 'full'))) request.reply_mode = 'compact'
    if (own(request, 'doc')) request.doc = read(request.doc, 'doc', owner)
    // read() above authenticates the reference, including its session and lifetime.
    if (own(args?.doc, refKey)) {
      const source = snapshots.get(args.doc[refKey])
      if (name === 'figure_save_project' && !own(request, 'expected_sha256') &&
          source.savedPath && request.path && !request.create_only) {
        const target = projectPath(request.path)
        if (source.savedPath === target) request.expected_sha256 = source.savedHash
        else if (source.previous?.path === target) request.expected_sha256 = source.previous.hash
        else request.create_only = true
      } else if (reply_mode !== 'full') {
        bases.set(args, pick(source, ['owner','kind','docId','savedPath','savedHash','previous']))
      }
    }
    for (const key of ['table', 'data']) {
      if (own(request[key], refKey)) request[key] = read(request[key], 'table', owner)
    }
    if (Array.isArray(request.ops)) {
      // Only expand declared table slots. The core still validates approval,
      // target, mapping, source and version for every data replacement.
      request.ops = request.ops.map(op =>
        ['set_chart_data', 'apply_template'].includes(op?.op) && own(op.data, refKey)
          ? {...op, data: read(op.data, 'table', owner)} : op)
    }
    if (Array.isArray(request.patterns)) {
      request.patterns = request.patterns.map(p => own(p?.table, refKey)
        ? {...p, table: read(p.table, 'table', owner)} : p)
    }
    if (own(request.data?.inline, refKey)) {
      request.data = {...request.data, inline: read(request.data.inline, 'table', owner)}
    }
    return request
  }

  function hasSavedVersion(payload) {
    return payload.ok === true && typeof payload.project_sha256 === 'string' &&
      /^[a-f0-9]{64}$/i.test(payload.project_sha256)
  }

  function prepare(name, args, exec, payload) {
    const owner = sessionId(exec)
    if (!payload || typeof payload !== 'object') return payload
    if (args?.detail_id && ['figure_templates','figure_journals'].includes(name)) {
      return summary(name, payload, args)
    }
    if (args && typeof args === 'object') {
      // Only a successful save of this exact immutable reference marks it
      // saved. A different branch can have the same document ID and revision.
      if (owner && name === 'figure_save_project' && hasSavedVersion(payload)) {
        const source = snapshots.get(args.doc?.[refKey])
        if (source?.owner === owner && source.kind === 'doc') {
          const target = projectPath(args.path || payload.path)
          if (source.savedPath && source.savedPath !== target) {
            source.previous = {path:source.savedPath, hash:source.savedHash}
          }
          source.saved = true
          source.savedHash = payload.project_sha256
          source.savedPath = target
        }
      }
      if (!owner || args.reply_mode === 'full') calls.delete(args)
      // A host can defer displaying a completed edit. Record its order and
      // idle deadline now, without caching a document until it is requested.
      else {
        const call = {name, owner, generation, order: ++sequence, preparedAt: clock()}
        if (payload.doc?.canvas && Array.isArray(payload.doc.elements)) {
          // Pin the branch base now. Rendering may be deferred past another save or eviction.
          const source = bases.get(args) ?? snapshots.get(args.doc?.[refKey])
          const docId = payload.doc.id
          call.sameDoc = Boolean(docId && source?.owner === owner &&
            source.kind === 'doc' && source.docId === docId)
          const saved = name === 'figure_load_project' && hasSavedVersion(payload)
          call.state = {saved, docId,
            previous: call.sameDoc ? source.previous : undefined,
            savedHash: saved ? payload.project_sha256 : (call.sameDoc ? source.savedHash : undefined),
            savedPath: saved ? projectPath(args.path) : (call.sameDoc ? source.savedPath : undefined)}
        }
        calls.set(args, call)
      }
      bases.delete(args)
    }
    return payload
  }

  function projectResult(call, args, payload) {
    const {name, owner} = call
    let result = summary(name, payload, args)
    function project(key, kind, extra, value = payload[key], state) {
      // Rendering an old message must never count as a new edit, displace
      // a newer draft or refresh an idle timer. Remember only the receipt.
      const receipts = call.receipts ??= Object.create(null)
      const receipt = receipts[key]
      if (receipt?.ref) expire()
      const expired = call.generation !== generation ||
        (!receipt && clock() - call.preparedAt >= idleMs) ||
        (receipt?.ref && !snapshots.has(receipt.ref[refKey]))
      const {ref, reason, pressure} = expired ? {reason:'expired'}
        : (receipts[key] ??= keep(value, kind, call, state))
      if (ref) {
        const projected = {...result, [key]: ref, ...extra}
        if (pressure) {
          projected.cache_warning = '缓存接近上限，旧引用可能失效。先用 figure_save_project 保存未存修改。'
          if (state?.savedHash && !state.saved) projected.base_project_sha256 = state.savedHash
        }
        return projected
      }
      // Keep the canonical result available to the caller without silently
      // inserting a document larger than the entire cache into a chat message.
      const projected = {...result}
      delete projected[key]
      if (reason === 'session_capacity') {
        projected.cache_warning = '缓存容量不足，已保留现有草稿。请先用 figure_save_project 保存未存修改。'
      }
      const next = kind === 'doc'
        ? '可将宿主完整返回的 doc 另存工程，或用 figure_load_project 加载已保存版本，有 project_sha256 时传给 expected_sha256。勿重复编辑。'
        : '请按数据块导入或通过完整 MCP 接口处理，核对文件版本及工作表。勿重复原请求。'
      projected.reference_unavailable = {field: key, reason,
        next_action: (expired ? '本次引用已过期。' : kind === 'doc' ? '本次文档未缓存。' : '表格未缓存。') + next}
      return projected
    }
    if (payload.doc?.canvas && Array.isArray(payload.doc.elements)) {
      const {sameDoc, state: {saved}} = call
      // Small projects already have a complete overview from the source
      // reference. Only narrow a successful, fully applied follow-up edit.
      const followUp = sameDoc &&
        payload.ok === true && payload.applied > 0 && payload.applied === args.ops?.length &&
        !payload.errors?.length
      const edited = name === 'figure_apply_edits' && (payload.doc.elements.length > 60 || followUp)
      const overview = docSummary(payload.doc, edited ? args : undefined)
      result = project('doc', 'doc', {overview,
        doc_state: saved ? 'saved' : 'unsaved',
        doc_hint: '原样传最新 doc，改后用 figure_save_project 保存。' +
          (overview.elements.some(e => e.text_omitted_bytes || e.name_omitted_bytes)
            ? '长标签已省略，用 figure_anchors 的 element_query 传 id 取全文。' : '') +
          (overview.omitted_elements ? '概览有省略，查元素用 figure_anchors 的 element_query，溯源用 figure_lineage。' : '')},
        payload.doc, call.state)
    } else if (name === 'figure_open_instrument' && Array.isArray(payload.table?.rows)) {
      result = project('table', 'table', {columns: payload.table.columns, row_count: payload.table.rows.length,
        table_hint: '用 data.inline 传入 table 引用，单位见 dataset.blocks。'})
    }
    if (payload.data?.rows && name === 'figure_open_data') {
      // Workbooks expose the sheet and byte fingerprint beside the table.
      // Retain them in the frozen input so edits to the external file cannot
      // silently replace the measurements between preview and chart creation.
      const table = payload.source_info ? {...payload.data, source_info: payload.source_info} : payload.data
      result = project('data', 'table', {data_hint: '用 data.inline 原样传入 data 引用。'}, table)
    }
    return result
  }

  return {
    expand, prepare,
    render(args, value) {
      const call = calls.get(args)
      if (!call) return text(value)
      const result = projectResult(call, args, value)
      return text(hasReplyMode(call) ? boundedJSON(result, COMPACT_BYTES) : result)
    },
    clear() { scheduleExpiry(Infinity); snapshots.clear(); generation++; size = 0 },
  }
}
