import { existsSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { spawn } from 'node:child_process'

const scriptDir = path.dirname(fileURLToPath(import.meta.url))
const root = path.dirname(scriptDir)

function findOnPath(name, pathValue) {
  for (const dir of String(pathValue || '').split(path.delimiter)) {
    if (!dir) continue
    const candidate = path.join(dir, process.platform === 'win32' ? `${name}.exe` : name)
    if (existsSync(candidate)) return candidate
  }
  return null
}

export function resolvePython(base = root, env = process.env) {
  if (env.FIGURE_PYTHON) return env.FIGURE_PYTHON
  const venv = process.platform === 'win32'
    ? path.join(base, '.venv', 'Scripts', 'python.exe')
    : path.join(base, '.venv', 'bin', 'python')
  if (existsSync(venv)) return venv
  const portable = process.platform === 'win32'
    ? path.join(base, 'runtime', 'python', 'python.exe')
    : path.join(base, 'runtime', 'python', 'bin', 'python')
  return existsSync(portable) ? portable : findOnPath('python3', env.PATH) || findOnPath('python', env.PATH) || 'python'
}

function run(args) {
  if (!args.length) {
    console.error('用法：node scripts/launch-python.mjs <脚本.py> [参数...]')
    process.exitCode = 2
    return
  }
  const script = path.isAbsolute(args[0]) ? args[0] : path.resolve(root, args[0])
  const env = { ...process.env }
  if (!env.FIGURE_NODE) env.FIGURE_NODE = process.execPath
  const child = spawn(resolvePython(), [script, ...args.slice(1)], {
    cwd: root,
    env,
    stdio: 'inherit',
    windowsHide: true
  })
  for (const signal of ['SIGINT', 'SIGTERM']) {
    process.on(signal, () => child.kill(signal))
  }
  child.on('error', (error) => {
    console.error(`无法启动 Python（${resolvePython()}）：${error.message}`)
    process.exitCode = 1
  })
  child.on('exit', (code, signal) => {
    if (signal && process.platform !== 'win32') {
      process.kill(process.pid, signal)
      return
    }
    process.exitCode = code ?? (signal === 'SIGINT' ? 130 : signal ? 143 : 1)
  })
}

if (process.argv[1] &&
    pathToFileURL(path.resolve(process.argv[1])).href === import.meta.url) {
  run(process.argv.slice(2))
}
