'use strict';
/*
 * AI 改图评测：走与工作台「发送」按钮相同的 FigAI.requestAssist（含一次自动修正），
 * 经本机 DSH 模型桥（默认 http://127.0.0.1:8771/chat）调用真实模型，
 * 校验 → 应用 → 用 cases.cjs 的判定检查结果。
 *
 *   node scripts/ai_eval/run_eval.cjs --mode oracle          # 用人工正确方案自检判定（不调模型）
 *   node scripts/ai_eval/run_eval.cjs --mode empty           # 空方案，除提问/越界类外应全部失败
 *   node scripts/ai_eval/run_eval.cjs --mode bridge --label baseline [--cases c01,c02]
 *
 * 结果写到 <out>/<label>-<时间>/：results.jsonl、summary.json、summary.md。
 */
const fs = require('fs');
const path = require('path');
const K = require('./kernel.cjs');
K.load();
const { FIXTURES, CASES, el } = require('./cases.cjs');
const F = globalThis;

function arg(name, def) {
  const i = process.argv.indexOf('--' + name);
  return i > 0 && process.argv[i + 1] ? process.argv[i + 1] : def;
}
const MODE = arg('mode', 'oracle');
const LABEL = arg('label', MODE);
const BRIDGE = arg('bridge', 'http://127.0.0.1:8771/chat');
const TIMEOUT_MS = Number(arg('timeout-ms', '180000'));
const APP_TIMEOUT_MS = 60000; // 工作台「设置」里的默认 AI 超时
const ONLY = arg('cases', '') ? new Set(arg('cases', '').split(',')) : null;
const REPEAT = Math.max(1, Number(arg('repeat', '1')));
const OUT = arg('out', path.join(K.ROOT, 'docs', 'optimization', 'ai_eval'));

const clone = (v) => JSON.parse(JSON.stringify(v));
const stableData = (doc) => (doc.elements || []).filter((e) => e.type === 'chart')
  .map((e) => JSON.stringify({ id: e.id, type: e.chart.chartType, data: e.chart.data }));

function invariants(c, before, after, ops) {
  const errs = [];
  if (ops.some((o) => o && o.op === 'set_chart_data')) errs.push('出现 set_chart_data（不允许改数据）');
  if (JSON.stringify(stableData(before)) !== JSON.stringify(stableData(after))) errs.push('图表数据或图型被改动');
  const scope = new Set(c.scopeFn ? c.scopeFn(before) : (c.scope || []));
  const ids = new Set([...before.elements, ...after.elements].map((e) => e.id));
  for (const id of ids) {
    if (scope.has(id)) continue;
    const b = el(before, id), a = el(after, id);
    if (JSON.stringify(b || null) !== JSON.stringify(a || null)) errs.push('误改了范围外元素 ' + id);
  }
  return errs;
}

async function getPlan(c, doc, calls) {
  if (MODE === 'oracle') return { reply: 'oracle', ops: typeof c.oracle === 'function' ? c.oracle() : clone(c.oracle) };
  if (MODE === 'empty') return { reply: 'empty', ops: [] };
  return F.FigAI.requestAssist({ doc: clone(doc), instruction: c.text, anchors: [], selection: c.selection || [], history: [] });
}

async function main() {
  if (MODE === 'bridge') {
    F.FigAI.config({ apiKey: 'harness', proxyUrl: BRIDGE });
  }
  const origChat = F.FigAI.chat;
  let calls = [];
  F.FigAI.chat = async function (messages, opts) {
    const t0 = Date.now();
    const rec = { prompt_chars: JSON.stringify(messages).length, ms: 0, text: null, error: null };
    calls.push(rec);
    try {
      const res = await origChat.call(this, messages, Object.assign({}, opts, { timeoutMs: TIMEOUT_MS }));
      rec.text = res.text;
      return res;
    } catch (e) {
      rec.error = (e && e.message) || String(e);
      if (e && e.body) rec.error += ' | ' + String(e.body).slice(0, 300);
      throw e;
    } finally {
      rec.ms = Date.now() - t0;
    }
  };

  const stamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
  const dir = path.join(OUT, LABEL + '-' + stamp);
  fs.mkdirSync(dir, { recursive: true });
  const results = [];
  for (let rep = 1; rep <= REPEAT; rep++) for (const c of CASES) {
    if (ONLY && !ONLY.has(c.id)) continue;
    calls = [];
    const doc = FIXTURES[c.fx]();
    const before = clone(doc);
    const t0 = Date.now();
    const row = { id: c.id, rep, fx: c.fx, text: c.text, pass: false, stage: '', why: '' };
    try {
      const r = await getPlan(c, doc, calls);
      const ops = Array.isArray(r.ops) ? r.ops : [];
      Object.assign(row, { reply: String(r.reply || '').slice(0, 1500), ops, repaired: !!r.repaired, ops_error: r.ops_error || null });
      let after = clone(before);
      if (ops.length) {
        const v = F.FigOps.validateAll(ops, clone(before));
        if (v && v.ok === false) throw Object.assign(new Error('校验失败：' + v.errors.join('；')), { stage: 'validate' });
        try { after = F.FigOps.applyAll(clone(before), ops, { label: 'eval', source: 'ai' }).doc; } catch (e) {
          throw Object.assign(e, { stage: 'apply' });
        }
      }
      const inv = invariants(c, before, after, ops);
      const j = c.judge(before, after, { ops, reply: r.reply || '' });
      row.pass = j.pass && inv.length === 0;
      row.stage = row.pass ? 'ok' : (inv.length ? 'invariant' : (r.ops_error ? 'ops_rejected' : (ops.length ? 'wrong_result' : 'no_ops')));
      row.why = [j.why, ...inv, r.ops_error ? 'ops_error: ' + r.ops_error : ''].filter(Boolean).join('；');
    } catch (e) {
      row.stage = e.stage || 'request_error';
      row.why = (e && e.message) || String(e);
    }
    row.ms = Date.now() - t0;
    row.calls = calls.map((x) => ({ ms: x.ms, prompt_chars: x.prompt_chars, error: x.error, text: x.text && x.text.slice(0, 20000) }));
    row.over_app_timeout = calls.some((x) => x.ms > APP_TIMEOUT_MS);
    results.push(row);
    fs.appendFileSync(path.join(dir, 'results.jsonl'), JSON.stringify(row) + '\n');
    console.log((row.pass ? 'PASS ' : 'FAIL ') + c.id + '#' + rep + ' [' + row.stage + '] ' + row.ms + 'ms ' + (row.pass ? '' : row.why).slice(0, 200));
  }

  const n = results.length;
  const ms = results.map((r) => r.ms).sort((a, b) => a - b);
  const q = (p) => (ms.length ? ms[Math.min(ms.length - 1, Math.floor(p * ms.length))] : null);
  const count = (f) => results.filter(f).length;
  const summary = {
    label: LABEL, mode: MODE, lib: K.LIB, repeat: REPEAT, bridge: MODE === 'bridge' ? BRIDGE : null, cases: n,
    pass: count((r) => r.pass),
    stages: results.reduce((m, r) => (m[r.stage] = (m[r.stage] || 0) + 1, m), {}),
    repaired: count((r) => r.repaired),
    model_calls: results.reduce((s, r) => s + r.calls.length, 0),
    over_app_timeout_60s: count((r) => r.over_app_timeout),
    latency_ms: { p50: q(0.5), p90: q(0.9), max: ms[ms.length - 1] || null },
    failed: results.filter((r) => !r.pass).map((r) => ({ id: r.id, stage: r.stage, why: r.why.slice(0, 300) })),
  };
  fs.writeFileSync(path.join(dir, 'summary.json'), JSON.stringify(summary, null, 2));
  const md = ['# AI 评测 ' + LABEL, '', '通过 ' + summary.pass + '/' + n + '；自动修正 ' + summary.repaired +
    '；模型调用 ' + summary.model_calls + '；超过 60s 默认超时 ' + summary.over_app_timeout_60s +
    '；耗时 p50 ' + summary.latency_ms.p50 + 'ms / p90 ' + summary.latency_ms.p90 + 'ms', '',
  '| 用例 | 轮次 | 指令 | 结果 | 阶段 | 原因 |', '|---|---|---|---|---|---|',
  ...results.map((r) => '| ' + r.id + ' | ' + r.rep + ' | ' + r.text + ' | ' + (r.pass ? '通过' : '失败') + ' | ' + r.stage + ' | ' + String(r.why).replace(/\|/g, '/').slice(0, 160) + ' |')];
  fs.writeFileSync(path.join(dir, 'summary.md'), md.join('\n') + '\n');
  console.log(JSON.stringify({ dir, pass: summary.pass, cases: n, stages: summary.stages, latency_ms: summary.latency_ms }));
}

main().catch((e) => { console.error(e); process.exit(1); });
