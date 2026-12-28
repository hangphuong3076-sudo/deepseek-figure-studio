// Browser entry of the SciX bundle: drop raw data, get four figures, take one. What was measured is read from the file; the
// user can choose it before or correct it afterwards.
// All reading and drawing happens in the local worker. This file only uploads, asks and shows. The pictures of all four
// templates come first; the files of the chosen one are written while the user already looks at it.
if (typeof window !== 'undefined' && typeof window.__ModuleLoader__?.load === 'function') {
  window.__ModuleLoader__.load({
    id: 'scix-figure-studio',
    factory(require) {
      const {createElement: h, Fragment, useState, useRef, useEffect} = require('react')
      const id = 'scix-figure-studio'
      const kind = 'figure-studio'
      const PANEL_TITLE = '科研绘图助理'
      const MAX_UPLOAD = 32 * 1024 * 1024
      const MAX_FILES = 12
      const PICTURES = 'image/png,image/jpeg,image/webp,image/gif'

      const CARDS = {
        journal:['标准期刊版', '单栏 89 mm，全部样品画在一起，图例避开曲线'],
        compare:['双栏对比版', '双栏 183 mm，一个样品一格，尽量统一坐标'],
        stack:['叠放瀑布版', '单栏 89 mm，逐条错开，名称写在线旁'],
        annotated:['精修标注版', '自动标出实测峰位，标签避开曲线'],
        bars:['柱状图 ± 误差', '重复测量自动算均值和 SD，也可用误差列'],
        box:['箱线图 + 数据点', '每组至少 3 个原始值，数据点全部画出'],
      }
      const FOUR = ['journal', 'compare', 'stack', 'annotated']
      const USE = {png:['PNG', '放进 Word、PPT'], pdf:['PDF', '投稿'], svg:['SVG', '再编辑']}
      // Instrument files say little as text or not at all. A click on one of them opens this panel.
      const RAW = ['wdf', 'spa', 'raw', 'ras', 'rasx', 'brml', 'xrdml', 'vms', 'spe', 'sle', 'mpr', 'ndax', 'qgd', 'mzml', 'mzxml']

      // Only what the readers really open is listed.
      const KINDS = [
        {id:'general', name:'通用图表', shape:'rise', cards:['journal', 'compare', 'bars', 'box'],
          tests:'折线、误差棒、柱状图、箱线图', formats:'CSV、TSV、TXT、JSON、XLSX、XLS'},
        {id:'electrochem', name:'电化学', shape:'drop', note:'自动标 10 mA cm⁻² 电位、CV 峰电位或容量保持率',
          tests:'CV、LSV、EIS（Nyquist）、恒流充放电、循环 / 倍率', formats:'CHI、BioLogic（.mpt / .mpr）、Gamry（.dta）、Autolab、Neware、LAND；CSV、TXT、XLSX'},
        {id:'spectrum', name:'光谱', shape:'peaks',
          tests:'拉曼、红外、UV-Vis、PL、NMR', formats:'Renishaw（.wdf）、Horiba（.txt）、Nicolet（.spa）、Bruker OPUS、JCAMP-DX；CSV、TXT、XLSX'},
        {id:'diffraction', name:'XRD', shape:'sharp',
          tests:'粉末衍射', formats:'Rigaku（.ras / .rasx）、Bruker（.raw / .brml）、PANalytical（.xrdml）；CSV、TXT、XLSX'},
        {id:'surface', name:'XPS', shape:'step',
          tests:'全谱、高分辨谱', formats:'VAMAS（.vms）、Thermo Avantage（.xlsx）、PHI（.spe）、SPECS（.sle）；CSV、TXT、XLSX'},
        {id:'thermal', name:'BET / 热分析', shape:'fall', note:'自动标 BET 比表面积、5% 失重温度或 DSC 峰温',
          tests:'吸脱附等温线、TGA、DSC', formats:'Autosorb、Micromeritics、AIF、NETZSCH、Mettler、TA；CSV、TXT、XLSX'},
        {id:'chromatography', name:'质谱 / 色谱', shape:'chrom', note:'自动标保留时间或 m/z',
          tests:'TIC 色谱图、EI 质谱棒图', formats:'Shimadzu（.qgd）、Agilent（.ms）、mzML、mzXML、NetCDF、MGF；CSV、TXT。Thermo / Waters 的 .raw 请先用 msconvert 转成 mzML'},
        {id:'her_raman', name:'HER + 拉曼', tests:'极化曲线与拉曼左右并排，自动算 ID/IG', formats:'CSV、TXT、XLSX',
          pair:[['左图：极化曲线', '第一列电位（V），其余每列一个样品的电流密度（mA/cm²）'], ['右图：拉曼光谱', '两列：拉曼位移、强度']]},
        {id:'kinetics_dsf', name:'酶动力学 + DSF', tests:'动力学与热稳定性左右并排，自动算 Tm 和 ΔTm', formats:'CSV、XLSX', reference:true,
          pair:[['左图：动力学', '底物浓度 + 各组重复列，如 WT_1、WT_2'], ['右图：DSF', '温度 + 两组荧光信号，组名与左图一致']]},
      ]
      // pictures: what each template looks like, or why it does not suit the data. made: the files that were written.
      // Both remember what they were drawn from. A picture of older data or labels only fills the gap until the new one comes.
      // auto: the headings of the file decide about the kind, until the user does.
      const START = {auto:true, kind:'general', variant:'journal', files:[], folder:'', edits:{}, pictures:{}, made:{}, reference:null, demo:false}
      const originOf = ({auto, kind, files, edits}) => JSON.stringify([auto || kind, files.map(f => f?.path), edits])
      const pictures = files => files.length > 0 && files.every(f => f.type && PICTURES.includes(f.type))
      const OTHERS = '正在画其余模板…'
      const WRITING = '正在写入 SVG、PDF 和 PNG…'
      const memory = new Map()          // the panel remounts when the tab is hidden; keep the work of each session

      const css = `
        .scix-figure {
          --fg:var(--dsw-alias-label-primary,CanvasText);
          --muted:var(--dsw-alias-label-secondary,color-mix(in srgb,currentColor 73%,transparent));
          --line:var(--dsw-alias-border-l2,color-mix(in srgb,currentColor 18%,transparent));
          --soft:color-mix(in srgb,var(--fg) 5%,transparent);
          --teal:color-mix(in srgb,#009d8a 73%,var(--fg));
          --wash:color-mix(in srgb,#009d8a 10%,transparent);
          color:var(--fg);font:inherit;font-size:var(--dsh-content-font-size-secondary,14px);line-height:1.55;
          outline:none;overflow:auto;overscroll-behavior:contain;height:100%;min-width:0;overflow-wrap:anywhere;container-type:inline-size
        }
        .scix-figure * {box-sizing:border-box}
        .scix-figure :is(h2,h3,p,ul,figure,dl,dd) {margin:0;padding:0}
        .scix-figure .sheet {display:grid;gap:18px;padding:18px;max-width:680px;margin:auto;grid-template-columns:minmax(0,1fr)}
        .scix-figure .stack {display:grid;gap:10px;grid-template-columns:minmax(0,1fr)}
        .scix-figure .row {display:flex;align-items:center;flex-wrap:wrap;gap:8px}
        .scix-figure .row > .push {margin-inline-start:auto}
        .scix-figure h2 {display:flex;gap:8px;align-items:center;font-size:17px;line-height:1.4;font-weight:650}
        .scix-figure h3 {font-size:14px;font-weight:600}
        .scix-figure :is(small,.note) {font-size:12px;color:var(--muted)}
        .scix-figure :is(button,input) {margin:0;font:inherit;line-height:1.5;color:inherit;min-width:0;border:1px solid var(--line);border-radius:8px;background:transparent;padding:6px 10px}
        .scix-figure button {cursor:pointer;transition:background-color .14s,border-color .14s}
        .scix-figure button:hover:enabled {background:var(--soft);border-color:var(--teal)}
        .scix-figure :is(button,input,summary):focus-visible {outline:2px solid var(--teal);outline-offset:2px}
        .scix-figure :disabled {opacity:.6;cursor:default}
        .scix-figure .chip {border-radius:999px;font-size:12.5px}
        .scix-figure [aria-pressed=true] {background:var(--wash);border-color:var(--teal);color:var(--teal);font-weight:600}
        .scix-figure .cards {display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
        .scix-figure .card {display:grid;gap:4px;padding:10px;text-align:left;align-content:start;border-radius:10px;color:var(--fg);font-weight:400}
        .scix-figure .card :is(svg,img) {width:100%;height:auto;aspect-ratio:16/9;object-fit:contain;display:block;background:#fff;border-radius:6px;border:1px solid var(--line)}
        .scix-figure .card[data-unfit] svg {opacity:.35}
        .scix-figure .card small {display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
        .scix-figure .card strong {font-size:13px;font-weight:600}
        .scix-figure .card[aria-pressed=true] {box-shadow:0 0 0 1px var(--teal)}
        .scix-figure .card[aria-pressed=true] strong {color:var(--teal)}
        .scix-figure .drop {width:100%;display:flex;align-items:center;gap:12px;text-align:left;padding:14px 12px;border-style:dashed;border-radius:11px;background:var(--soft)}
        .scix-figure .drop[data-active=true] {border-color:var(--teal);background:var(--wash)}
        .scix-figure .drop svg {flex:none;color:var(--teal)}
        .scix-figure .drop span {display:grid;gap:1px;min-width:0}
        .scix-figure .file {display:inline-flex;align-items:center;gap:4px;max-width:100%;background:var(--soft);border-radius:7px;padding:3px 4px 3px 9px;font-size:12.5px}
        .scix-figure .file button {border:0;padding:0 6px;line-height:1.5}
        .scix-figure .primary {background:#007568;border-color:transparent;color:#fff;font-weight:600}
        .scix-figure .primary:hover:enabled {background:#00675d;border-color:transparent}
        .scix-figure .box {border:1px solid var(--line);border-radius:11px;padding:12px;background:var(--soft)}
        .scix-figure .alert {border-radius:9px;padding:9px 12px;background:color-mix(in srgb,#e27821 11%,transparent);border-inline-start:3px solid #d07e2c;user-select:text}
        .scix-figure .preview {padding:0;border-radius:9px;overflow:hidden;background:#fff;display:block;width:100%}
        .scix-figure .preview:disabled {opacity:1}
        .scix-figure .preview img {display:block;max-width:100%;max-height:520px;margin:auto}
        .scix-figure [data-stale=true] {opacity:.45}
        .scix-figure ul {display:grid;gap:3px;padding-inline-start:17px;font-size:12.5px;user-select:text}
        .scix-figure code {font:12px/1.5 ui-monospace,Consolas,monospace;user-select:all}
        .scix-figure summary {cursor:pointer;font-size:13px}
        .scix-figure details > :not(summary) {margin-top:8px}
        .scix-figure .fields .samples {grid-column:1/-1;display:grid;gap:5px;max-height:230px;overflow:auto;padding:2px}
        .scix-figure .samples label {display:grid;grid-template-columns:auto minmax(0,1fr);gap:8px;align-items:center}
        .scix-figure .range input {width:92px}
        .scix-figure .take button {display:grid;text-align:left;line-height:1.35}
        .scix-figure .fields {display:grid;grid-template-columns:auto minmax(0,1fr);gap:6px 10px;align-items:center;font-size:12.5px}
        .scix-figure dl {display:grid;gap:8px;font-size:12px;user-select:text}
        .scix-figure dt {font-weight:600}
        .scix-figure dd {color:var(--muted)}
        .scix-figure .busy::before {content:'';display:inline-block;width:12px;height:12px;margin-inline-end:7px;vertical-align:-2px;border:2px solid var(--teal);border-right-color:transparent;border-radius:50%;animation:scix-figure-spin .7s linear infinite}
        .scix-figure .sr-only {position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
        @keyframes scix-figure-spin {to {transform:rotate(1turn)}}
        @media (prefers-reduced-motion:reduce) {.scix-figure .busy::before {animation:none}}
        @container (max-width:330px) {.scix-figure .sheet {padding:12px}.scix-figure .card {padding:7px}}
      `

      const icon = (d, size) => h('svg', {width:size, height:size, viewBox:'0 0 24 24', fill:'none', stroke:'currentColor',
        strokeWidth:1.8, strokeLinecap:'round', strokeLinejoin:'round', 'aria-hidden':true}, h('path', {d}))
      const mark = (size = 20) => icon('M3 3v18h18 M6 15h2c2 0 2-10 4-10s2 12 4 12c1.5 0 2-6 5-6', size)
      const uploadIcon = () => icon('M12 16V4 M7 9l5-5 5 5 M4 16v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3', 26)

      // Thumbnails show the layout of a template, drawn with a curve typical for the chosen figure.
      const bump = (t, c, w, a) => a * Math.exp(-(((t - c) / w) ** 2))
      const SHAPES = {
        rise:t => 0.08 + 0.85 * (1 - Math.exp(-4 * t)),
        drop:t => 0.95 - 0.85 / (1 + Math.exp((t - 0.45) * 13)),
        peaks:t => 0.07 + bump(t, 0.3, 0.05, 0.85) + bump(t, 0.5, 0.045, 0.6) + bump(t, 0.8, 0.07, 0.3),
        sharp:t => 0.07 + bump(t, 0.2, 0.014, 0.88) + bump(t, 0.45, 0.014, 0.5) + bump(t, 0.6, 0.014, 0.35) + bump(t, 0.84, 0.014, 0.26),
        step:t => 0.1 + 0.12 * t + bump(t, 0.62, 0.08, 0.72) + bump(t, 0.38, 0.09, 0.3),
        fall:t => 0.93 - 0.72 / (1 + Math.exp(-(t - 0.5) * 16)),
        chrom:t => 0.06 + bump(t, 0.22, 0.018, 0.4) + bump(t, 0.5, 0.02, 0.88) + bump(t, 0.76, 0.02, 0.55),
      }
      const TINT = ['#1565A0', '#CA501A', '#008369']
      function thumb(shape, variant) {
        const f = SHAPES[shape], out = []
        const frame = (x, y, w, t) => out.push(h('rect', {key:out.length, x, y, width:w, height:t, fill:'none', stroke:'#555', strokeWidth:0.8}))
        const line = (x, y, w, t, color, scale = 1, shift = 0) => out.push(h('path', {key:out.length, fill:'none', stroke:color, strokeWidth:1.2, strokeLinejoin:'round',
          d:Array.from({length:91}, (_, i) => (i ? 'L' : 'M') + (x + w * i / 90).toFixed(1) + ' ' + (y + t - 1 - (t - 2) * (f(i / 90) * scale + shift)).toFixed(1)).join('')}))
        const dash = (x1, y1, x2, y2, color = '#555', width = 1.2) => out.push(h('path', {key:out.length, d:`M${x1} ${y1}L${x2} ${y2}`, stroke:color, strokeWidth:width}))
        const word = (x, y, text) => out.push(h('text', {key:out.length, x, y, fontSize:6, fill:'#444', textAnchor:'middle', fontFamily:'Arial'}, text))
        if (variant === 'journal') {
          frame(36, 6, 88, 58)
          TINT.forEach((color, i) => { line(36, 6, 88, 58, color, 0.92 - i * 0.2); dash(shape === 'fall' || shape === 'drop' ? 42 : 104, 12 + i * 5, shape === 'fall' || shape === 'drop' ? 50 : 112, 12 + i * 5, color) })
        } else if (variant === 'compare') {
          for (let i = 0; i < 3; i++) { frame(8 + i * 49, 16, 44, 38); line(8 + i * 49, 16, 44, 38, TINT[i], 0.92 - i * 0.18) }
        } else if (variant === 'stack') {
          frame(36, 4, 76, 62)
          TINT.forEach((color, i) => { line(36, 4, 76, 62, color, 0.3, 0.02 + i * 0.32); dash(116, 58 - i * 19, 128, 58 - i * 19, color, 1.8) })
        } else if (variant === 'annotated') {
          frame(36, 6, 88, 58)
          line(36, 6, 88, 58, TINT[0], 0.8)
          const spots = {rise:[], drop:[[52, 20, 'E₁₀']], peaks:[[62, 13, '1350'], [81, 23, '1585']], sharp:[[54, 13, '25.3'], [76, 32, '37.8'], [90, 40, '48.0']],
            step:[[91, 17, '284.8']], fall:[[60, 52, 'T₅%']], chrom:[[56, 37, '3.2'], [80, 13, '9.9'], [103, 30, '12.6']]}[shape]
          spots.forEach(([x, y, text]) => word(x, y, text))
        } else if (variant === 'bars') {
          frame(36, 6, 88, 58);
          [0.4, 0.62, 0.86, 0.55].forEach((v, i) => {
            const x = 44 + i * 20, top = 64 - 52 * v
            out.push(h('rect', {key:out.length, x, y:top, width:13, height:64 - top, fill:TINT[i % 3], opacity:0.85}))
            dash(x + 6.5, top - 4, x + 6.5, top + 4, '#222', 0.9); dash(x + 4, top - 4, x + 9, top - 4, '#222', 0.9)
          })
        } else {
          frame(36, 6, 88, 58);
          [44, 32, 21].forEach((y, i) => {
            const x = 46 + i * 25
            dash(x + 8, y - 8, x + 8, y + 20, '#333', 0.9)
            out.push(h('rect', {key:out.length, x, y, width:16, height:12, fill:'#C9D3E6', stroke:'#333', strokeWidth:0.8}))
            dash(x, y + 6, x + 16, y + 6, '#222', 1.4);
            [[3, -4], [11, 3], [6, 9], [13, 15]].forEach(([dx, dy]) => out.push(h('circle', {key:out.length, cx:x + dx, cy:y + dy, r:1.1, fill:'#444'})))
          })
        }
        return h('svg', {viewBox:'0 0 160 70', 'aria-hidden':true}, out)
      }

      async function api(action, body, signal, headers) {
        const raw = body instanceof Blob
        const response = await fetch('/scix-figure-studio/api/' + action, {method:'POST', signal, body:raw ? body : JSON.stringify(body),
          headers:{'content-type':raw ? 'application/octet-stream' : 'application/json', ...headers}})
        const data = await response.json().catch(() => null)
        if (!response.ok || data?.ok !== true) throw new Error(data?.error || '没有收到结果。请确认玻尔没有重启，再试一次。')
        return data
      }

      // The project file this tab was opened with, if it was opened by a click on one.
      function clickedFile(address, sessionId) {
        const start = 'dsh-resource://file/session/' + encodeURIComponent(sessionId) + '/'
        try { return address?.startsWith(start) ? address.slice(start.length).split('/').map(decodeURIComponent).join('/') : '' } catch { return '' }
      }

      function Body({sessionId, inputActions, useTabInfo}) {
        const {tab} = useTabInfo(), file = clickedFile(tab.navigation?.address || tab.contentId, sessionId)
        return h(Panel, {key:sessionId + file, sessionId, inputActions, tab, file})
      }

      function Panel({sessionId, inputActions, tab, file}) {
        const place = sessionId + file
        const [view, setView] = useState(() => memory.get(place) || START)
        const [jobs, setJobs] = useState({})
        const [error, setError] = useState(null)
        const [drag, setDrag] = useState(-1)
        const [aiNote, setAiNote] = useState('')
        const [said, setSaid] = useState({})
        const [tuning, setTuning] = useState(false)
        const pending = useRef({})
        const picker = useRef(null)
        const target = useRef(null)
        const shown = useRef(null)
        const warm = useRef(false)
        const chosen = KINDS.find(k => k.id === view.kind)
        const ready = chosen.pair ? !!(view.files[0] && view.files[1]) : view.files.length > 0
        const slot = chosen.pair ? 'pair' : view.variant
        const origin = originOf(view)
        const pictureOf = variant => view.pictures[variant] && (view.pictures[variant].of === origin || jobs.main) ? view.pictures[variant] : null
        const picture = pictureOf(slot)
        const outdated = !!picture && picture.of !== origin
        const result = picture?.src ? {...picture, ...(view.made[slot]?.of === origin && view.made[slot])} : null
        const latest = useRef(view)
        const save = next => { latest.current = next; memory.set(place, next); setView(next) }
        const patch = part => save({...latest.current, ...part})

        useEffect(() => {
          const stop = () => Object.values(pending.current).forEach(job => job.abort())
          tab.signal?.addEventListener('abort', stop)
          return () => { tab.signal?.removeEventListener('abort', stop); stop() }
        }, [tab.signal])

        useEffect(() => { if (file && !view.files.length) redraw({peek:true, files:[{path:file, name:file.split('/').pop()}]}) }, [])
        useEffect(() => { if (picture?.src) shown.current?.scrollIntoView({block:'nearest', behavior:'smooth'}) }, [picture?.src])

        const say = (text, at = 'main') => setJobs(now => ({...now, [at]:text}))
        const busy = Object.values(jobs).find(Boolean) || ''
        const [slow, setSlow] = useState(false)
        // Only before the first figure: the host may still have to prepare Python.
        useEffect(() => {
          setSlow(false)
          if (!busy || Object.keys(view.pictures).length) return
          const timer = setTimeout(() => setSlow(true), 6000)
          return () => clearTimeout(timer)
        }, [!busy])

        // One drawing at a time: the newest click replaces what is still running. A screenshot or the workbench does not.
        async function run(label, job, at = 'main') {
          pending.current[at]?.abort()
          const controller = pending.current[at] = new AbortController()
          say(label, at)
          setError(null)
          try {
            await job(controller.signal)
          } catch (problem) {
            if (!controller.signal.aborted) {
              setError({at, text:String(problem?.message || problem)})
            }
          } finally {
            if (pending.current[at] === controller) say('', at)
          }
        }

        // Whatever is missing: the picture of the chosen template, those of the others, then the files of the chosen one.
        // `wish`: a correction of the user. When it cannot be drawn, the figure stays as it was.
        async function draw(next, signal, wish = false) {
          const step = part => { signal.throwIfAborted(); next = {...next, ...part}; patch(part) }
          const missing = (kept, variant) => kept[variant]?.of !== originOf(next)
          const kindOf = () => KINDS.find(k => k.id === next.kind)
          if (kindOf().pair) {
            const {files, edits, demo} = next
            const {preview, ...made} = await api('pair', {sessionId, recipe:next.kind, demo, ...(!demo && {left_path:files[0].path, right_path:files[1].path}),
              ...(edits.reference_group && {reference_group:edits.reference_group}), ...(edits.y_label && {y_label:edits.y_label})}, signal)
            return step({pictures:{pair:{of:originOf(next), src:preview}}, made:{pair:{of:originOf(next), ...made}}, edits})
          }
          const quick = body => api('quick', {sessionId, ...(next.auto ? {kind:'general'} : {kind:next.kind, fixed:true}), ...(next.files.length ? {sources:next.files.map(f => f.path)} : {demo:true}), ...next.edits, ...body}, signal)
          const look = async variants => {
            const {previews, sources} = await quick({variants})
            if (!next.files.length) step({files:sources.map(path => ({path, name:path.split('/').pop()})), folder:sources[0].split('/').slice(0, 2).join('/')})
            if (wish && previews[next.variant]?.error) throw new Error(previews[next.variant].error)
            const pictures = {...next.pictures}
            for (const [variant, {svg, ...rest}] of Object.entries(previews))
              pictures[variant] = {of:originOf(next), ...rest, ...(svg && {src:'data:image/svg+xml,' + encodeURIComponent(svg)})}
            // The file says what was measured: show the templates that belong to it.
            step({pictures, kind:pictures[next.variant].kind || (next.auto ? 'general' : next.kind), edits:next.edits})
          }
          if (missing(next.pictures, next.variant)) await look([next.variant])
          for (;;) {
            const cards = kindOf().cards || FOUR, others = cards.filter(variant => missing(next.pictures, variant))
            if (others.length) { say(OTHERS); await look(others) }
            const unfit = next.pictures[next.variant].error
            if (!unfit) break
            const fit = cards.find(variant => next.pictures[variant].src)
            if (!fit) return setError({at:'main', text:unfit})
            setSaid({main:'「' + CARDS[next.variant][0] + '」不适合这份数据，已换成「' + CARDS[fit][0] + '」。'})
            step({variant:fit, kind:next.pictures[fit].kind})
          }
          if (next.peek || !missing(next.made, next.variant)) return
          say(WRITING)
          const made = await quick({variant:next.variant})
          step({made:{...next.made, [next.variant]:{of:originOf(next), ...made}}})
        }

        // Another kind keeps the data. Only two files side by side need their own two places.
        function pickKind(auto, next) {
          pending.current.main?.abort()
          say('')
          setError(null)
          setSaid({})
          if (next.pair || chosen.pair || !view.files.length) return save({...START, auto, kind:next.id, reference:view.reference})
          const {technique, samples, x_range, ...edits} = view.edits
          redraw({auto, kind:next.id, edits, variant:(next.cards || FOUR).includes(view.variant) ? view.variant : 'journal'})
        }
        function pickVariant(variant) {
          const next = {...view, variant}
          save(next)
          setError(null)
          if (ready) run('正在换模板…', signal => draw(next, signal))
        }
        function redraw(part) {
          const next = {...view, ...part}
          save(next)
          run('正在重画…', signal => draw(next, signal))
        }
        const apply = edits => run('正在重画…', signal => draw({...view, edits:{...view.edits, ...edits}}, signal, true)
          .catch(problem => { if (!signal.aborted) setError({at:'result', text:problem.message}) }))

        async function store(files, signal, {folder = '', role = 'data'} = {}) {
          const saved = []
          for (const file of files) {
            if (!file.size) throw new Error('「' + file.name + '」是空文件。')
            if (file.size > MAX_UPLOAD) throw new Error('「' + file.name + '」超过 32 MiB。请点最下面的「打开完整工作台」，在工作台里直接导入。')
            const data = await api('upload', file, signal, {'x-figure-session':sessionId, 'x-figure-name':encodeURIComponent(file.name), 'x-figure-role':role,
              ...(folder && {'x-figure-folder':encodeURIComponent(folder)})})
            folder = data.folder
            saved.push({path:data.file, name:data.name})
          }
          return {folder, saved}
        }

        // slot: 0 or 1 in a paired figure, 'add' to keep the files that are already there, 'reference' for the screenshot.
        function take(list, slot) {
          const files = [...list || []]
          if (!files.length || !sessionId) return
          if (slot !== 'reference' && pictures(files)) {
            slot = 'reference'
            setSaid({main:'这是图片，已当作参考截图收在下面的「让 AI 来画」里。画图还需要原始数据文件。'})
          } else setSaid({})
          if (slot !== 'reference') setTuning(false)
          if (slot === 'reference') {
            return run('正在保存截图…', async signal => {
              const {saved, folder} = await store(files.slice(0, 1), signal, {folder:view.folder, role:'reference'})
              patch({folder:view.folder || folder, reference:saved[0]})
            }, 'ai')
          }
          run('正在读取数据…', async signal => {
            if (!chosen.pair && files.length + (slot === 'add' ? view.files.length : 0) > MAX_FILES) throw new Error('一张图最多 ' + MAX_FILES + ' 个数据文件。请减少文件，或分成几张图。')
            const keep = slot === 'add' || (chosen.pair && view.files.some(Boolean) && !view.demo)
            const {folder, saved} = await store(chosen.pair ? files.slice(0, 1) : files, signal, {folder:keep ? view.folder : ''})
            const all = chosen.pair ? [0, 1].map(i => i === slot ? saved[0] : view.demo ? undefined : view.files[i]) : slot === 'add' ? [...view.files, ...saved] : saved
            patch({files:all, folder, demo:false, peek:false, ...(!chosen.pair && {edits:slot === 'add' ? {...view.edits, samples:undefined} : {}})})
            const next = latest.current
            if (chosen.pair ? all[0] && all[1] && (!chosen.reference || next.edits.reference_group) : true) {
              say('正在出图…')
              await draw(next, signal)
            }
          })
        }
        function browse(slot) {
          target.current = slot
          picker.current.accept = slot === 'reference' ? PICTURES : ''
          picker.current.multiple = slot !== 'reference' && !chosen.pair
          picker.current.click()
        }
        function remove(index) {
          const files = chosen.pair ? view.files.map((f, i) => i === index ? undefined : f) : view.files.filter((_, i) => i !== index)
          if (!chosen.pair && files.length) redraw({files, demo:false, edits:{...view.edits, samples:undefined}})
          else save({...view, files, demo:false})
        }
        const demo = () => { const next = {...view, files:[], folder:'', edits:{}, demo:true}; save(next); run('正在用示例数据出图…', signal => draw(next, signal)) }

        async function openFile(name) {
          const path = result.output_directory + '/' + name
          try {
            await tab.actions.openResource('dsh-resource://file/session/' + encodeURIComponent(sessionId) + '/' + path.split('/').map(encodeURIComponent).join('/'))
          } catch {
            setError({at:'result', text:'这里打不开预览，请点「打开文件夹」：' + path})
          }
        }
        const workbench = body => run('正在打开工作台…', async signal => {
          const {url} = await api('workbench', {sessionId, ...body}, signal)
          patch({url})
          try { window.open(url, '_blank', 'noopener,noreferrer') } catch {}
        }, 'workbench')

        const openFolder = (path, at) => run('正在打开文件夹…', signal => api('folder', {sessionId, path}, signal), at)
        async function copyPicture() {
          const png = api('picture', {sessionId, path:result.output_directory + '/figure.png'})
            .then(({png}) => new Blob([Uint8Array.from(atob(png), c => c.charCodeAt(0))], {type:'image/png'}))
          png.catch(() => {})
          try {
            await navigator.clipboard.write([new ClipboardItem({'image/png':png})])
            setSaid({result:'已复制图片，可以直接粘贴到 Word、PPT 或聊天里。'})
          } catch { setSaid({result:'这里不能直接复制图片，请点「打开文件夹」。'}) }
        }

        async function insert(text, at) {
          try {
            await inputActions.insertText(text, inputActions.captureInsertion())
            setSaid({[at]:'已放进聊天输入框。检查一下，点发送就交给 AI 了。'})
          } catch {
            try {
              await navigator.clipboard.writeText(text)
              setSaid({[at]:'没能放进输入框，已复制到剪贴板。请粘贴到聊天里发送。'})
            } catch {
              setSaid({[at]:'没能放进输入框。请先在左侧打开这个会话的聊天，再点一次。'})
            }
          }
        }
        const plainAsk = () => insert('用科研绘图把 ' + (view.files.filter(Boolean).map(f => '`' + f.path + '`').join('、') || '`文件名.csv`') + ' 画成叠放图。', 'ai')
        const changeByAi = project => insert('请修改这张图：`' + result.output_directory + '/' + project
          + '`。先用 figure_load_project 打开，改好后用 figure_export_bundle 导出到旁边的新文件夹，不要覆盖原图。\n要改的地方：', 'result')

        // The agent reads both files itself, so the draft carries project paths and not just names.
        function askAi() {
          const data = view.files.filter(Boolean)
          const text = [
            '请按参考截图的版式，用我的原始数据画一张「' + chosen.name + '」图。现成模板不合适，不要直接套用。',
            '- 参考截图：`' + view.reference.path + '`（先打开看清图型、分面、配色、标注和坐标范围）',
            '- 原始数据：' + data.map(f => '`' + f.path + '`').join('、'),
            aiNote.trim() && '- 我的补充要求：' + aiNote.trim(),
            '要求：',
            '1. 数值只能来自数据文件。截图只参考样式，不要抄截图里的数据。列名或单位不明确时先问我。',
            '2. 用科研绘图工具出图，再用 figure_export_bundle 把 SVG、PDF 和 300 DPI PNG 导出到 `' + view.folder + '/AI定制`。它报告的遮挡和越界要改好再交付。',
            '3. 完成后告诉我哪些地方和截图不同，以及原因。',
          ].filter(Boolean).join('\n')
          return insert(text, 'ai')
        }
        function onPaste(event) {
          const image = [...event.clipboardData?.files || []].find(f => f.type.startsWith('image/'))
          if (image) { event.preventDefault(); take([image], 'reference') }
        }

        const dropZone = (slot, title, hint) => h('button', {key:slot, type:'button', className:'drop', 'data-active':drag === slot, disabled:!sessionId, 'data-slot':slot,
          onClick:() => browse(slot),
          onDragOver:e => { e.preventDefault(); setDrag(slot) }, onDragLeave:() => setDrag(-1),
          onDrop:e => { e.preventDefault(); setDrag(-1); take(e.dataTransfer?.files, slot) }},
        uploadIcon(), h('span', null, h('strong', null, title), h('small', null, hint)))
        const fileChip = (file, index) => file && h('span', {key:file.path, className:'file'}, file.name,
          h('button', {type:'button', 'aria-label':'移除 ' + file.name, onClick:() => remove(index)}, '×'))
        const opened = view.url && h('p', {className:'note'}, '没有自动弹出？', h('a', {href:view.url, target:'_blank', rel:'noopener noreferrer'}, '点这里打开工作台'))
        const failure = at => error?.at === at && h('p', {role:'alert', className:'alert', 'data-error':at}, error.text)
        const told = at => h('p', {role:'status', className:said[at] ? 'note' : 'sr-only', 'data-said':at}, said[at])
        const plain = view.auto && picture?.src && picture.kind === 'general' && picture.ask?.technique
        const about = !view.auto || chosen.pair ? chosen.tests
          : !picture?.src || outdated ? '不确定就用「自动识别」，放进数据后按表头判断。'
          : picture.kind !== 'general' ? '认出来是「' + chosen.name + '」（' + picture.template.technique + '）。认错了就在上面改，数据不用重新放。'
          : plain ? '表头没写明是什么测量，先按通用图表画。知道的话在上面选一下。' : '按通用图表画。想换种类就在上面选，数据不用重新放。'
        const wake = () => { if (!warm.current && sessionId) { warm.current = true; api('warm', {sessionId}).catch(() => {}) } }
        // A file may be dropped anywhere. A picture is a reference, never data.
        const dropped = e => {
          if (e.defaultPrevented) return
          e.preventDefault()
          const files = [...e.dataTransfer?.files || []]
          if (!chosen.pair || pictures(files)) take(files, 0)
        }
        const shownErrors = new Map(error?.at === 'main' ? [[error.text, '上方提示']] : [])
        const cardHint = v => {
          const reason = pictureOf(v)?.error
          if (!reason) return v === 'annotated' && chosen.note || CARDS[v][1]
          if (shownErrors.has(reason)) return '原因见' + shownErrors.get(reason)
          shownErrors.set(reason, '「' + CARDS[v][0] + '」')
          return reason
        }
        const cards = !chosen.pair && h('div', {className:'stack'},
          h('h3', null, '3. 挑一种画法'),
          h('div', {className:'cards', role:'group', 'aria-label':'模板'}, (chosen.cards || FOUR).map(v =>
            h('button', {key:v, type:'button', className:'card', 'data-variant':v, 'aria-pressed':view.variant === v,
              'data-unfit':pictureOf(v)?.error ? '' : undefined, onClick:() => view.variant !== v && pickVariant(v)},
            pictureOf(v)?.src ? h('img', {src:pictureOf(v).src, alt:'', 'data-stale':pictureOf(v).of !== origin}) : thumb(chosen.shape, v),
            h('strong', null, CARDS[v][0]), h('small', null, cardHint(v))))))

        // tabIndex: a click anywhere in the panel makes it the target of Ctrl+V.
        return h('section', {className:'scix-figure', 'data-figure-studio':true, 'aria-label':PANEL_TITLE, tabIndex:-1, onPaste,
          onPointerEnter:wake, onFocus:wake, onDragOver:e => e.preventDefault(), onDrop:dropped},
          h('style', null, css),
          h('input', {ref:picker, type:'file', multiple:!chosen.pair, className:'sr-only', tabIndex:-1, 'aria-hidden':true,
            onChange:e => { const files = [...e.target.files]; e.target.value = ''; take(files, target.current) }}),
          h('div', {className:'sheet'},
            h('div', {className:'row'}, h('h2', null, mark(), PANEL_TITLE), h('small', {className:'push'}, '本机计算，不上传')),

            h('div', {className:'stack'},
              h('h3', null, '1. 要画什么图'),
              h('div', {className:'row', role:'group', 'aria-label':'图的种类'},
                h('button', {type:'button', className:'chip', 'data-kind':'auto', 'aria-pressed':view.auto, onClick:() => view.auto || pickKind(true, KINDS[0])}, '自动识别'),
                KINDS.map(k => h('button', {key:k.id, type:'button', className:'chip', 'data-kind':k.id, 'aria-pressed':!view.auto && k === chosen,
                  onClick:() => (view.auto || k !== chosen) && pickKind(false, k)}, k.name))),
              h('p', {className:'note', 'data-about':true}, about)),

            h('div', {className:'stack'},
              h('h3', null, '2. 放入数据'),
              chosen.pair
                ? chosen.pair.map(([title, hint], i) => h('div', {key:i, className:'stack'}, dropZone(i, title, hint),
                  view.files[i] && h('div', {className:'row'}, fileChip(view.files[i], i))))
                : [dropZone(0, view.files.length ? '换一组数据' : '点击选择数据文件，或直接拖进来', 'CSV、Excel、TXT 和仪器原始文件都行，不用先整理。每个样品一个文件时可以一次选多个'),
                  view.files.length > 0 && h('div', {key:'files', className:'row'}, view.files.map(fileChip),
                    h('button', {type:'button', className:'chip', onClick:() => browse('add')}, '+ 再加文件'))],
              chosen.reference && h('form', {className:'row', onSubmit:e => {
                e.preventDefault()
                const reference_group = new FormData(e.target).get('group').trim()
                if (reference_group && ready) apply({reference_group})
                else save({...view, edits:{...view.edits, reference_group}})
              }},
              h('label', {htmlFor:id + '-group'}, '参照组名'),
              h('input', {id:id + '-group', name:'group', defaultValue:view.edits.reference_group || '', placeholder:'与表头一致，如 WT', required:true}),
              h('button', {type:'submit', className:'primary', disabled:!!busy || !ready}, '出图'),
              h('small', null, 'ΔTm = 另一组 − 参照组')),
              !view.files.some(Boolean) && h('div', {className:'row'},
                h('button', {type:'button', className:'chip', 'data-demo':true, disabled:!sessionId || !!busy, onClick:demo}, '手头没有数据？用示例试一试')),
              !view.auto && h('p', {className:'note'}, '支持：' + chosen.formats),
              !sessionId && h('p', {className:'alert'}, '请先打开一个本地项目会话。'),
              h('p', {role:'status', className:busy ? 'busy' : 'sr-only'}, busy, slow && ' 第一次使用要先准备运行环境，请再等一会儿。'),
              told('main'),
              failure('main')),

            cards,

            result && h('div', {ref:shown, className:'stack box', 'data-result':true},
              h(Result, {key:slot + JSON.stringify([result.titles, result.samples, view.edits.x_range]), result, edits:view.edits, chosen, stale:outdated, tuning, setTuning,
                keep:view.peek && (() => redraw({peek:false})), apply, openFile, openFolder, copyPicture, workbench, changeByAi}),
              jobs.main ? h('p', {className:'note busy'}, jobs.main) : told('result'),
              failure('result')),
            result && failure('workbench'),
            result && opened,

            h('div', {className:'stack box', 'data-ai':true},
              h('h3', null, '让 AI 来画'),
              h('div', {className:'row'}, h('span', null, '在聊天里用大白话说就行，如「把这个文件画成叠放图，只要 800–2000」。'),
                h('button', {type:'button', className:'chip', 'data-plain-ask':true, disabled:!sessionId, onClick:plainAsk}, '放进聊天输入框')),
              h('p', {className:'note'}, '有想照着画的图，就再给一张截图（可以按 Ctrl+V 粘贴）。截图和数据存在项目里，由你确认后发送。'),
              h('div', {className:'row'},
                h('button', {type:'button', disabled:!sessionId, onClick:() => browse('reference')}, view.reference ? '换一张截图' : '选择参考截图'),
                view.reference && h('span', {className:'file'}, view.reference.name,
                  h('button', {type:'button', 'aria-label':'移除截图', onClick:() => patch({reference:null})}, '×')),
                h('small', null, view.files.some(Boolean) ? '数据：' + view.files.filter(Boolean).map(f => f.name).join('、') : '还没有数据，请先在上面放入')),
              h('input', {type:'text', value:aiNote, 'aria-label':'补充要求', placeholder:'补充要求（选填），如：只画 B 和 C，配色照截图', onChange:e => setAiNote(e.target.value)}),
              h('div', {className:'row'},
                h('button', {type:'button', className:'primary', 'data-ask':true, disabled:!view.reference || !view.files.some(Boolean) || !!busy, onClick:askAi}, '照着截图画')),
              failure('ai'),
              told('ai')),

            h('div', {className:'stack'},
              h('div', {className:'row'},
                h('button', {type:'button', 'data-earlier':true, disabled:!sessionId, onClick:() => openFolder('科研绘图', 'workbench')}, '以前画的图'),
                h('button', {type:'button', disabled:!sessionId || !!busy, onClick:() => workbench({})}, '打开完整工作台'),
                view.files[0] && h('button', {type:'button', disabled:!!busy, onClick:() => workbench({source:view.files[0].path})}, '用工作台导入「' + view.files[0].name + '」'),
                h('small', null, '分峰拟合、谱库检索、逐项微调、超大文件')),
              !result && failure('workbench'),
              !result && opened,
              h('details', null, h('summary', null, '全部支持的格式'),
                h('dl', null, KINDS.map(k => h('div', {key:k.id}, h('dt', null, k.name + '：' + k.tests), h('dd', null, k.formats))))),
              h('details', null, h('summary', null, '数据怎么处理'),
                h('ul', null,
                  h('li', null, '由固定代码读取和绘制，不经过 AI。同一份数据、同一个模板，结果总是相同。'),
                  h('li', null, '只用文件里写明的列名和单位。没写明的会在结果里列出来，不会替你编。'),
                  h('li', null, '每张图附可编辑工程、源文件 SHA-256 和数据来源记录。'),
                  h('li', null, '一条曲线超过 10,000 个点时只画看得出差别的点，与全部画出相差不到 0.05 mm，结果里会写明。'),
                  h('li', null, '工作台里的 EI 谱库是 MassBank 2026.11 开放子集 1,964 条（CC BY / CC BY-SA），检索结果只是候选。'))))))
      }

      function Result({result, edits, chosen, stale, tuning, setTuning, keep, apply, openFile, openFolder, copyPicture, workbench, changeByAi}) {
        const {template, drawn, titles, ask = {}, notes = [], unused = [], sheets = [], samples = [], x_span:span} = result
        const warnings = result.warnings || []
        const written = !!result.output_directory
        const project = (result.delivery_files || []).find(name => name.endsWith('.figureproj.json'))
        const names = drawn?.series.map(s => s.name) || []
        return h('div', {className:'stack', 'data-stale':stale},
          h('button', {type:'button', className:'preview', title:'打开原图', 'data-written':written, disabled:!written, onClick:() => openFile('figure.png')},
            h('img', {src:result.src, alt:chosen.name + (template ? ' · ' + template.name : '') + ' 预览'})),
          template && h('p', {className:'note', 'data-summary':true}, [
            template.technique, template.name, template.width_mm + ' × ' + template.height_mm + ' mm',
            '画了 ' + names.length + (names.length && drawn.series.length > 1 ? ' 组：' : ' 条：') + names.slice(0, 8).join('、') + (names.length > 8 ? ' 等' : ''),
          ].filter(Boolean).join(' · ')),
          ask.technique && h('div', {className:'alert stack', 'data-ask-technique':true},
            h('p', null, '文件里没写明是什么测量，横轴先标成了「' + titles[0] + '」。这是哪种数据？'),
            h('div', {className:'row'}, ask.technique.map(({key, name}) =>
              h('button', {key, type:'button', className:'chip', 'data-technique':key, disabled:stale, onClick:() => apply({technique:key, samples:undefined})}, name)))),
          !ask.technique && ask.y && h('div', {className:'alert stack', 'data-ask-unit':true},
            h('p', null, '文件里没写明纵轴', ask.y.length ? '单位，图上先标了「unit not given」。是哪一个？' : '的名称或单位。请在下面填写。'),
            ask.y.length > 0 && h('div', {className:'row'}, ask.y.map(text => h('button', {key:text, type:'button', className:'chip', disabled:stale, onClick:() => apply({y_label:text})}, text)))),
          (warnings.length > 0 || unused.length > 0) && h('div', {className:'alert', 'data-warnings':true}, h('ul', null,
            unused.length > 0 && h('li', {key:'unused'}, '没有画的列：' + unused.join('、')),
            warnings.map((text, i) => h('li', {key:i}, text)))),
          notes.length > 0 && h('ul', {className:'note', 'data-notes':true}, notes.map((text, i) => h('li', {key:i}, text))),
          sheets.length > 1 && h('div', {className:'row', 'data-sheets':true}, h('small', null, '画哪一组'), sheets.map(name =>
            h('button', {key:name, type:'button', className:'chip', disabled:stale, 'aria-pressed':name === result.sheet,
              onClick:() => name !== result.sheet && apply({sheet:name, samples:undefined, x_range:undefined})}, name))),
          titles && h('details', {open:tuning || !!(ask.y && !ask.y.length && !ask.technique), 'data-tune':true, onToggle:e => setTuning(e.currentTarget.open)},
            h('summary', null, '微调：' + ['坐标轴标题', samples.length && '样品名', span && '横轴范围'].filter(Boolean).join('、')),
            h('form', {className:'fields', onSubmit:e => {
              e.preventDefault()
              const form = new FormData(e.target), text = name => (form.get(name) || '').trim(), next = {}
              if (text('x') !== titles[0]) next.x_label = text('x')
              if (text('y') !== titles[1]) next.y_label = text('y')
              const wanted = samples.map((s, i) => [s, form.has('on' + i), text('name' + i) || s.name])
              if (wanted.some(([s, on, name]) => on !== s.drawn || on && name !== s.shown)) next.samples = Object.fromEntries(wanted.map(([s, on, name]) => [s.name, on && name]))
              const range = ['low', 'high'].map((name, i) => text(name) ? Number(text(name)) : span?.[i])
              if (span && String(range) !== String(edits.x_range || span)) next.x_range = String(range) === String(span) ? undefined : range
              if (Object.keys(next).length) apply(next)
            }},
            h('label', {htmlFor:id + '-x'}, '横轴'), h('input', {id:id + '-x', name:'x', defaultValue:titles[0], maxLength:80}),
            h('label', {htmlFor:id + '-y'}, '纵轴'), h('input', {id:id + '-y', name:'y', defaultValue:edits.y_label || titles[1], maxLength:80}),
            span && h(Fragment, null, h('span', null, '范围'), h('span', {className:'row range'}, ['low', 'high'].map((name, i) => h(Fragment, {key:name}, i > 0 && '到',
              h('input', {name, type:'number', step:'any', 'aria-label':'横轴' + (i ? '到' : '从'), placeholder:String(span[i]), defaultValue:edits.x_range?.[i] ?? ''}))))),
            samples.length > 0 && h('div', {className:'samples', role:'group', 'aria-label':'画哪些样品，叫什么'}, samples.map((s, i) =>
              h('label', {key:s.name}, h('input', {type:'checkbox', name:'on' + i, defaultChecked:s.drawn, 'aria-label':'画 ' + s.name}),
                h('input', {name:'name' + i, defaultValue:s.shown, maxLength:60, title:'文件里叫「' + s.name + '」', 'aria-label':s.name + ' 在图上的名字'})))),
            h('span'), h('span', {className:'row'}, h('button', {type:'submit', className:'primary', disabled:stale}, '应用'),
              ['x_label', 'y_label', 'samples', 'x_range'].some(key => edits[key]) &&
                h('button', {type:'button', disabled:stale, onClick:() => apply({x_label:undefined, y_label:undefined, samples:undefined, x_range:undefined})}, '恢复成文件里的')))),
          keep ? h('div', {className:'row'}, h('button', {type:'button', className:'primary', 'data-keep':true, disabled:stale, onClick:keep}, '存成 PNG、PDF 和 SVG'),
            h('small', null, '现在只是看看，还没有往项目里写文件')) : h('div', {className:'row take'},
            h('button', {type:'button', className:'primary', 'data-copy':true, disabled:!written, onClick:copyPicture}, '复制图片'),
            Object.entries(USE).map(([ext, [name, use]]) => h('button', {key:ext, type:'button', 'data-open':ext, disabled:!written, title:'打开 ' + name, onClick:() => openFile('figure.' + ext)}, name, h('small', null, use))),
            h('button', {type:'button', 'data-folder':true, disabled:!written, onClick:() => openFolder(result.output_directory, 'result')}, '打开文件夹')),
          titles && !keep && h('div', {className:'row'}, h('small', null, '还要改？'),
            h('button', {type:'button', 'data-change':true, disabled:!project, onClick:() => changeByAi(project)}, '让 AI 改这张图'),
            h('button', {type:'button', 'data-edit':true, disabled:!project, onClick:() => workbench({project:result.output_directory + '/' + project})}, '在工作台里精修')),
          !keep && h('small', null, ...(written ? ['已存到项目里的 ', h('code', null, result.output_directory)] : [WRITING])))
      }

      return {
        inject:['slots', 'sidebarRightTabs', 'sidebarRight'],
        apply(ctx) {
          ctx.effect(() => ctx.sidebarRightTabs.register({id, kind, title:() => PANEL_TITLE, guide:[{id:'open', title:() => PANEL_TITLE}],
            patterns:RAW.map(ext => '*.' + ext)}))
          const seat = 'sidebar.right.pane.tab'
          ctx.slots.inject(seat, () => ctx.slots.register({name:seat, key:id}, Body))
          const titleSeat = 'sidebar.right.pane.tab.title'
          ctx.slots.inject(titleSeat, () => ctx.slots.register({name:titleSeat, key:id}, () => h('span', null, PANEL_TITLE)))
          const header = 'conversation.session.header.utilities'
          ctx.slots.inject(header, () => ctx.slots.register({name:header, id}, () =>
            h('button', {type:'button', 'aria-label':'打开科研绘图助理', title:'打开科研绘图助理',
              style:{display:'inline-flex', alignItems:'center', gap:5, height:28, padding:'0 9px', cursor:'pointer',
                border:'1px solid var(--dsw-alias-border-l1, currentColor)', color:'inherit', fontSize:12, borderRadius:7, background:'transparent'},
              onClick:() => ctx.sidebarRight.openTab(kind)}, mark(15), '绘图')))
        },
      }
    },
  })
}
