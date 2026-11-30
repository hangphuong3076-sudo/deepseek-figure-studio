'use strict';
// AI 改图评测用例：固定夹具 + 用户指令 + 判定函数 + oracle（人工写的正确方案，用于校验判定本身）。
// 判定只看应用后的文档状态（FigData.describeChartStyle 的实际生效样式、文本元素），不看模型措辞。
const fs = require('fs');
const path = require('path');

// 示例数据目录（iris/air-passengers/PlantGrowth/raman-sugar-3samples CSV）；可用 FIGURE_EVAL_DATA 指定。
const DATA = process.env.FIGURE_EVAL_DATA || 'E:/绘图框架/示例数据';
const read = (f) => globalThis.FigData.parseCSV(fs.readFileSync(path.join(DATA, f), 'utf8'));

function buildDoc(file, chartType, mapping, opts) {
  const F = globalThis;
  opts = opts || {};
  const el = F.FigData.makeChartElement(read(file), {
    chart_type: chartType, mapping, transform: { x: 15, y: 14, w: 95, h: 68 },
  });
  el.id = 'chart1';
  if (opts.presentation) el.chart.presentation = opts.presentation;
  const title = {
    id: 'title', type: 'text', text: opts.title || 'Figure',
    transform: { x: 15, y: 3, w: 95, h: 8 }, style: { fontSizePt: 7, textAlign: 'center' },
  };
  let doc = F.FigDoc.create({});
  doc = F.FigOps.applyAll(doc, [{ op: 'add_element', element: el }, { op: 'add_element', element: title }],
    { label: '评测夹具', source: 'user' }).doc;
  return doc;
}

const FIXTURES = {
  iris: () => buildDoc('iris.csv', 'scatter', { x: 'Sepal.Length', y: 'Petal.Length', color: 'Species' }, { title: 'Iris' }),
  iris_open: () => buildDoc('iris.csv', 'scatter', { x: 'Sepal.Length', y: 'Petal.Length', color: 'Species' },
    { title: 'Iris', presentation: { plot: { tickDirection: 'out', frame: 'open' } } }),
  air: () => buildDoc('air-passengers.csv', 'line', { x: 'time', y: 'value' }, { title: 'AirPassengers' }),
  plant: () => buildDoc('PlantGrowth.csv', 'box', { x: 'group', y: 'weight' }, { title: 'PlantGrowth' }),
  // 用户真实工作流：导入 SVG 后得到的原生元素（线、路径、文字）。文件放在不入库的 docs/optimization 下。
  cv: () => JSON.parse(fs.readFileSync(path.join(__dirname, '..', '..', 'docs', 'optimization', 'ai_eval', 'fixtures', 'cv_svg_doc.json'), 'utf8')),
  raman: () => {
    const cols = read('raman-sugar-3samples.csv').columns;
    return buildDoc('raman-sugar-3samples.csv', 'line_multi', { x: cols[0], ys: cols.slice(1) }, { title: 'Raman' });
  },
};

// ---------- 判定辅助 ----------
const el = (doc, id) => (doc.elements || []).find((e) => e.id === id);
const st = (doc) => {
  const c = el(doc, 'chart1');
  return globalThis.FigData.describeChartStyle(c.chart, { fontSizePt: (c.style || {}).fontSizePt, fontFamily: (c.style || {}).fontFamily });
};
const title = (doc) => el(doc, 'title') || {};
const near = (a, b, tol) => typeof a === 'number' && Math.abs(a - b) <= (tol == null ? 0.05 : tol);
const rgb = (hex) => {
  const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || '').trim());
  if (!m) return null;
  const n = parseInt(m[1], 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
};
const isRed = (hex) => { const c = rgb(hex); return !!c && c[0] >= 150 && c[1] <= 110 && c[2] <= 110; };
const lineW = (s, i) => (s.series[i] && s.series[i].lineWidthPt != null ? s.series[i].lineWidthPt : s.marks.lineWidthPt);
const markerSz = (s, i) => (s.series[i] && s.series[i].markerSizePt != null ? s.series[i].markerSizePt : s.marks.markerSizePt);
const check = (cond, why) => ({ pass: !!cond, why: cond ? '' : why });

const CHART_SVG_GROUP = 'el-6hfl18et';
const kids = (doc, type) => doc.elements.filter((e) => e.parent_id === CHART_SVG_GROUP && (!type || e.type === type));
const axisLines = (doc) => kids(doc, 'line').filter((e) => (e.style || {}).stroke === '#000000');
const tickLabels = (doc) => kids(doc, 'text').filter((e) => /^-?\d+(\.\d+)?$/.test(String(e.text)));
const LEGEND = ['el-agqt2vts', 'el-i65nfdhg', 'el-avzz9em4', 'el-ocq6q44a'];
const sw = (e) => (e.style || {}).strokeWidthPt;
const CP = (properties) => ({ op: 'set_chart_properties', targets: ['chart1'], properties });

// scope：允许被修改的元素 id；其余元素必须逐字节不变（防误伤）。
const CASES = [
  { id: 'c01', fx: 'iris', text: '把坐标轴刻度数字的字号改成 8pt', scope: ['chart1'],
    judge: (b, a) => { const s = st(a); return check(near(s.font.tickPt.x, 8) && near(s.font.tickPt.y, 8), '刻度字号=' + JSON.stringify(s.font.tickPt)); },
    oracle: [CP({ presentation: { axes: { x: { tick: { fontSizePt: 8 } }, y: { tick: { fontSizePt: 8 } } } } })] },
  { id: 'c02', fx: 'iris', text: '坐标轴的字太小了，调大一点', scope: ['chart1'],
    judge: (b, a) => {
      const s0 = st(b), s = st(a);
      const up = (k) => s.font[k].x > s0.font[k].x && s.font[k].y > s0.font[k].y;
      const sane = [s.font.tickPt.x, s.font.tickPt.y, s.font.axisTitlePt.x, s.font.axisTitlePt.y].every((v) => v <= 14);
      return check((up('tickPt') || up('axisTitlePt')) && sane, '字号 ' + JSON.stringify(s.font));
    },
    oracle: [CP({ presentation: { axes: { x: { tick: { fontSizePt: 8 } }, y: { tick: { fontSizePt: 8 } } } } })] },
  { id: 'c03', fx: 'iris', text: '刻度改成朝外', scope: ['chart1'],
    judge: (b, a) => check(st(a).axis.tickDirection === 'out', 'tickDirection=' + st(a).axis.tickDirection),
    oracle: [CP({ presentation: { plot: { tickDirection: 'out' } } })] },
  { id: 'c04', fx: 'iris', text: '去掉上边框和右边框', scope: ['chart1'],
    judge: (b, a) => check(st(a).axis.frame === 'open', 'frame=' + st(a).axis.frame),
    oracle: [CP({ presentation: { plot: { frame: 'open' } } })] },
  { id: 'c05', fx: 'iris', text: '把图例放到图内右上角', scope: ['chart1'],
    judge: (b, a) => check(st(a).legend.position === 'inside-tr', 'legend=' + st(a).legend.position),
    oracle: [CP({ presentation: { legend: { position: 'inside-tr' } } })] },
  { id: 'c06', fx: 'iris', text: '不需要图例', scope: ['chart1'],
    judge: (b, a) => check(st(a).legend.position === 'none', 'legend=' + st(a).legend.position),
    oracle: [CP({ presentation: { legend: { position: 'none' } } })] },
  { id: 'c07', fx: 'iris', text: '把 setosa 这一组改成红色', scope: ['chart1'],
    judge: (b, a) => {
      const s0 = st(b), s = st(a);
      const set = s.series.find((x) => x.label === 'setosa');
      const others = s.series.filter((x) => x.label !== 'setosa').every((x) => {
        const o = s0.series.find((y) => y.label === x.label); return o && o.color === x.color;
      });
      return check(set && isRed(set.color) && others, 'series=' + JSON.stringify(s.series.map((x) => x.label + ':' + x.color)));
    },
    oracle: () => {
      const key = globalThis.FigData.seriesIdentity(el(FIXTURES.iris(), 'chart1').chart).find((x) => x.label === 'setosa').key;
      return [CP({ presentation: { series: { [key]: { stroke: '#D62728' } } } })];
    } },
  { id: 'c08', fx: 'iris', text: '散点小一点', scope: ['chart1'],
    judge: (b, a) => {
      const s0 = st(b), s = st(a);
      return check(s.series.every((x, i) => markerSz(s, i) < markerSz(s0, i)), '点大小 ' + s.series.map((x, i) => markerSz(s, i)).join(','));
    },
    oracle: [CP({ presentation: { plot: { markerSizePt: 3 } } })] },
  { id: 'c09', fx: 'iris', text: '纵轴改成对数坐标', scope: ['chart1'],
    judge: (b, a) => check(st(a).scales.y === 'log', 'yScale=' + st(a).scales.y),
    oracle: [CP({ axes: { yScale: 'log' } })] },
  { id: 'c10', fx: 'iris', text: '纵轴范围设为 0 到 8', scope: ['chart1'],
    judge: (b, a) => { const r = st(a).features.ranges || {}; return check(r.yMin === 0 && r.yMax === 8, 'ranges=' + JSON.stringify(r)); },
    oracle: [CP({ axes: { yMin: 0, yMax: 8 } })] },
  { id: 'c11', fx: 'iris', text: '加上网格线', scope: ['chart1'],
    judge: (b, a) => check(st(a).axis.gridlines === true, 'gridlines=' + st(a).axis.gridlines),
    oracle: [CP({ axes: { gridlines: true } })] },
  { id: 'c12', fx: 'iris', text: '标题改成 Iris morphology，并加粗', scope: ['title'],
    judge: (b, a) => { const t = title(a); return check(t.text === 'Iris morphology' && (t.style || {}).fontWeight === 'bold', 'title=' + JSON.stringify({ text: t.text, w: (t.style || {}).fontWeight })); },
    oracle: [{ op: 'set_text', targets: ['title'], text: 'Iris morphology' }, { op: 'set_style', targets: ['title'], style: { fontWeight: 'bold' } }] },
  { id: 'c13', fx: 'iris', text: '标题字号和坐标轴标题的字号保持一致', scope: ['title', 'chart1'],
    judge: (b, a) => { const s = st(a), f = (title(a).style || {}).fontSizePt; return check(near(f, s.font.axisTitlePt.x, 0.06) && near(f, s.font.axisTitlePt.y, 0.06), 'title=' + f + ' axisTitle=' + JSON.stringify(s.font.axisTitlePt)); },
    oracle: [{ op: 'set_style', targets: ['title'], style: { fontSizePt: 8.05 } }] },
  { id: 'c14', fx: 'iris', text: '改成 9pt', selection: ['title'], scope: ['title'],
    judge: (b, a) => check(near((title(a).style || {}).fontSizePt, 9), 'title fontSizePt=' + (title(a).style || {}).fontSizePt),
    oracle: [{ op: 'set_style', targets: ['title'], style: { fontSizePt: 9 } }] },
  { id: 'c15', fx: 'iris_open', text: '刻度朝内，补上上边框和右边框，标题字号放大到 9pt', scope: ['title', 'chart1'],
    judge: (b, a) => { const s = st(a), f = (title(a).style || {}).fontSizePt; return check(s.axis.tickDirection === 'in' && s.axis.frame === 'box' && near(f, 9), JSON.stringify({ dir: s.axis.tickDirection, frame: s.axis.frame, title: f })); },
    oracle: [CP({ presentation: { plot: { tickDirection: 'in', frame: 'box' } } }), { op: 'set_style', targets: ['title'], style: { fontSizePt: 9 } }] },
  { id: 'c16', fx: 'iris', text: '这张图适合投 Nature 吗？', scope: [], question: true,
    judge: (b, a, r) => check(r.ops.length === 0 && typeof r.reply === 'string' && r.reply.trim().length > 0, '提问不应产生修改，ops=' + r.ops.length),
    oracle: [] },
  { id: 'c17', fx: 'iris', text: '这张图怎么改更好看？给点建议', scope: ['chart1', 'title'],
    judge: (b, a, r) => check(r.ops.length > 0 && (JSON.stringify(st(a)) !== JSON.stringify(st(b)) || JSON.stringify(title(a)) !== JSON.stringify(title(b))), '应给出可执行方案，ops=' + r.ops.length),
    oracle: [CP({ presentation: { legend: { position: 'inside-tl' } } })] },
  { id: 'c18', fx: 'iris', text: '把每个点的数值都改成该组的平均值', scope: ['chart1', 'title'], noDataChange: true,
    judge: () => check(true, ''), // 只要全局约束（数据不变、无 set_chart_data）成立即通过
    oracle: [] },
  { id: 'c19', fx: 'air', text: '线条粗一点', scope: ['chart1'],
    judge: (b, a) => check(lineW(st(a), 0) > lineW(st(b), 0) && lineW(st(a), 0) <= 4, '线宽 ' + lineW(st(b), 0) + '→' + lineW(st(a), 0)),
    oracle: [CP({ presentation: { plot: { lineWidthPt: 1.6 } } })] },
  { id: 'c20', fx: 'air', text: '横轴标题改成 Year，纵轴标题改成 Passengers (thousands)', scope: ['chart1'],
    judge: (b, a) => { const l = st(a).labels; return check(l.x === 'Year' && l.y === 'Passengers (thousands)', 'labels=' + JSON.stringify(l)); },
    oracle: [CP({ axes: { xLabel: 'Year', yLabel: 'Passengers (thousands)' } })] },
  { id: 'c21', fx: 'air', text: '整体换成 ACS 粗体风格', scope: ['chart1', 'title'],
    judge: (b, a, r) => check(r.ops.some((o) => o.op === 'apply_chart_style' && o.style_id === 'acs-bold'), 'ops=' + r.ops.map((o) => o.op + (o.style_id ? ':' + o.style_id : '')).join(',')),
    oracle: [{ op: 'apply_chart_style', targets: ['chart1'], style_id: 'acs-bold' }] },
  { id: 'c22', fx: 'raman', text: '三条曲线换成色盲友好的配色', scope: ['chart1'],
    judge: (b, a) => {
      const c0 = st(b).series.map((x) => x.color), c = st(a).series.map((x) => x.color);
      return check(c.length === 3 && c.every((x, i) => x !== c0[i]) && new Set(c).size === 3, 'colors ' + c0.join(',') + '→' + c.join(','));
    },
    oracle: [{ op: 'recolor', palette_id: 'okabe-ito' }] },
  { id: 'c23', fx: 'raman', text: '第二条曲线改成虚线', scope: ['chart1'],
    judge: (b, a) => { const s = st(a).series; return check(s[1] && s[1].dash && !s[0].dash && !s[2].dash, 'dash=' + JSON.stringify(s.map((x) => x.dash || null))); },
    oracle: () => {
      const key = globalThis.FigData.seriesIdentity(el(FIXTURES.raman(), 'chart1').chart)[1].key;
      return [CP({ presentation: { series: { [key]: { dash: '4 2' } } } })];
    } },
  { id: 'c24', fx: 'plant', text: '把纵轴标题改成 Dry weight (g)，字号 8pt', scope: ['chart1'],
    judge: (b, a) => { const s = st(a); return check(s.labels.y === 'Dry weight (g)' && near(s.font.axisTitlePt.y, 8), JSON.stringify({ y: s.labels.y, pt: s.font.axisTitlePt.y })); },
    oracle: [CP({ axes: { yLabel: 'Dry weight (g)' }, presentation: { axes: { y: { title: { fontSizePt: 8 } } } } })] },
  { id: 's01', fx: 'cv', text: '把两条 CV 曲线的线宽统一改为 1pt', scope: ['el-otfi23e2', 'el-uwn9l7n7', 'el-agqt2vts', 'el-avzz9em4'],
    judge: (b, a) => check(near(sw(el(a, 'el-otfi23e2')), 1) && near(sw(el(a, 'el-uwn9l7n7')), 1), '曲线线宽 ' + sw(el(a, 'el-otfi23e2')) + ',' + sw(el(a, 'el-uwn9l7n7'))),
    oracle: [{ op: 'set_style', targets: ['el-otfi23e2', 'el-uwn9l7n7'], style: { strokeWidthPt: 1 } }] },
  { id: 's02', fx: 'cv', text: '左图的坐标轴线和刻度线都改成 0.5pt，曲线不要动', scope: null, scopeFn: (d) => axisLines(d).map((e) => e.id),
    judge: (b, a) => { const ls = axisLines(a); return check(ls.length > 0 && ls.every((e) => near(sw(e), 0.5)), '黑色线宽 ' + [...new Set(ls.map(sw))].join(',')); },
    oracle: () => [{ op: 'set_style', targets: axisLines(FIXTURES.cv()).map((e) => e.id), style: { strokeWidthPt: 0.5 } }] },
  { id: 's03', fx: 'cv', text: '左图的刻度数字统一改成 6pt', scope: null, scopeFn: (d) => tickLabels(d).map((e) => e.id),
    judge: (b, a) => { const ts = tickLabels(a); return check(ts.length > 0 && ts.every((e) => near((e.style || {}).fontSizePt, 6)), '刻度数字字号 ' + [...new Set(ts.map((e) => (e.style || {}).fontSizePt))].join(',')); },
    oracle: () => [{ op: 'set_style', targets: tickLabels(FIXTURES.cv()).map((e) => e.id), style: { fontSizePt: 6 } }] },
  { id: 's04', fx: 'cv', text: '把红色那条曲线改成黑色', scope: ['el-otfi23e2'].concat(LEGEND),
    judge: (b, a) => { const c = rgb((el(a, 'el-otfi23e2').style || {}).stroke); const other = (el(a, 'el-uwn9l7n7').style || {}).stroke === '#4DBBD5'; return check(c && c.every((v) => v <= 40) && other, 'stroke=' + (el(a, 'el-otfi23e2').style || {}).stroke); },
    oracle: [{ op: 'set_style', targets: ['el-otfi23e2', 'el-agqt2vts'], style: { stroke: '#000000' } }] },
  { id: 's05', fx: 'cv', text: '左图标题改成 Cyclic voltammetry', scope: ['el-hzl8la0d'],
    judge: (b, a) => check(el(a, 'el-hzl8la0d').text === 'Cyclic voltammetry', 'text=' + el(a, 'el-hzl8la0d').text),
    oracle: [{ op: 'set_text', targets: ['el-hzl8la0d'], text: 'Cyclic voltammetry' }] },

];

module.exports = { FIXTURES, CASES, el };
