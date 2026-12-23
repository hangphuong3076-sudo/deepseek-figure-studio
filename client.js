// DSH loads ./client as a browser script. Node and standalone viewers have no loader.
if (typeof window !== 'undefined' && typeof window.__ModuleLoader__?.load === 'function') {
  window.__ModuleLoader__.load({
    id: 'dsh-figure-studio',
    factory(require) {
      const {createElement: h, useState} = require('react')
      const workflows = [
        {
          title: '打开工作台',
          hint: '在本机查看或编辑图稿。打开会话返回的地址即可进入工作台。',
          prompt: '请调用 figure_open_viewer，返回本机工作台地址，保留当前画布。',
        },
        {
          title: 'HER 与拉曼光谱',
          hint: '左表为电位和电流密度，右表为双列 TXT 光谱，可含 # 注释。请在会话中提供两个文件的本地路径。',
          prompt: '请用 figure_data_pair 的 her_raman 模板，左图保留电流正负号，右图标明拉曼峰位和峰高比的基线口径。请核对单位，导出 SVG、PDF 和 300 DPI PNG 到空目录。缺少路径或单位不明确时先向我确认。',
        },
        {
          title: '动力学与 DSF',
          hint: '左表为底物浓度和各组重复测量，右表为温度和荧光强度。请提供两个文件的本地路径及参照组名。',
          prompt: '请用 figure_data_pair 的 kinetics_dsf 模板，按重复测量绘制均值和逐点 SD 误差棒。先确认参照组 reference_group 和单位，不能按列序推断。导出 SVG、PDF 和 300 DPI PNG 到空目录。',
        },
      ]
      const button = {
        cursor: 'pointer', font: 'inherit', color: 'inherit', padding: '5px 10px',
        borderRadius: 8, border: '1px solid color-mix(in srgb, currentColor 25%, transparent)',
        background: 'transparent',
      }
      const row = {display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap'}

      function Instruction({workflow}) {
        const [status, setStatus] = useState('')
        async function copy() {
          try {
            await window.navigator.clipboard.writeText(workflow.prompt)
            setStatus('已复制，请粘贴到会话中')
          } catch {
            setStatus('剪贴板不可用，请选中上方指令手动复制')
          }
        }
        return h('div', {style: {display: 'grid', gap: 10}},
          h('div', null, workflow.hint),
          h('div', {style: {userSelect: 'text', overflowWrap: 'anywhere', padding: '8px 12px',
            borderLeft: '3px solid currentColor', background: 'color-mix(in srgb, currentColor 5%, transparent)'}},
          workflow.prompt),
          h('div', {style: row},
            h('button', {type: 'button', style: button, onClick: copy}, '复制指令'),
            h('span', {role: 'status'}, status)))
      }

      function Panel() {
        const [active, select] = useState(0)
        return h('section', {'aria-label': '科研绘图', 'data-figure-studio': true,
          style: {display: 'grid', gap: 12, fontSize: 14, lineHeight: 1.6, minWidth: 0}},
        h('strong', null, '科研绘图'),
        h('div', {role: 'group', 'aria-label': '选择绘图任务', style: row},
          workflows.map(({title}, index) => h('button', {
            key: title, type: 'button', 'aria-pressed': index === active,
            style: index === active ? {...button, background: 'Highlight', color: 'HighlightText'} : button,
            onClick: () => select(index),
          }, title))),
        // Remount the copy status so a late clipboard reply cannot label another instruction.
        h(Instruction, {key: active, workflow: workflows[active]}))
      }

      return {
        inject: ['slots'],
        apply(ctx) {
          const name = 'plugins.bundle.config'
          ctx.slots.inject(name, () => ctx.slots.register({name, key: 'dsh-figure-studio'},
            ({view}) => view === 'summary' ? '科研绘图' : h(Panel)))
        },
      }
    },
  })
}
